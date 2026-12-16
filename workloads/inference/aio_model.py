"""One full-model inference process in Ampere's PyTorch image."""
import hashlib
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path('/work')
MODEL = ROOT/'model'
PROMPT = ('Summarize the following synthetic HPC job log. Identify the failing stage and suggest a next check.\n'
          + '\n'.join(f'job={4130+i} stage=mesh worker={i%4} cells={32000+i*16} status=ready' for i in range(16))
          + '\njob=4146 stage=solver worker=2 status=timeout peer=3 after_seconds=30\nSummary:')
PROMPT_SHA = 'd215f0a4f7ec9692858f1f53ed19722a9f9759d3695bf83ec7ed5f2273029d0e'
PROJECTIONS = {'self_attn': ('q_proj','k_proj','v_proj','o_proj'), 'mlp': ('gate_proj','up_proj','down_proj')}
MODE = int(os.environ.get('AIO_PROCESS_MODE','0'))


def emit(tag, data):
    print(tag + ' ' + json.dumps(data, separators=(',', ':')), flush=True)


def bind():
    groups = {}
    for cpu in sorted(os.sched_getaffinity(0)):
        path = Path('/sys/devices/system/cpu') / f'cpu{cpu}'
        nodes = sorted(path.glob('node[0-9]*'))
        if not nodes:
            continue
        core = tuple((path/'topology'/f).read_text().strip() for f in ('physical_package_id','core_id'))
        groups.setdefault(nodes[0].name, {}).setdefault(core, cpu)
    for numa, cores in sorted(groups.items()):
        if len(cores) >= 16:
            ids = list(cores.values())[:16]
            os.sched_setaffinity(0, ids)
            return dict(numa=numa, cpu_ids=ids)
    raise ValueError('Need 16 allowed physical cores in one NUMA node.')


def freeze_linears(torch, model):
    # Preserve the HF Qwen attention, cache, RoPE, norm, embeddings and LM head.
    # Freeze the same seven dense modules per decoder layer in both processes.
    count = 0
    for layer in model.model.layers:
        for block_name, names in PROJECTIONS.items():
            block = getattr(layer, block_name)
            for name in names:
                linear = getattr(block, name)
                example = torch.zeros(1, 1, linear.in_features, dtype=torch.float32)
                frozen = torch.jit.freeze(torch.jit.trace(linear.eval(), example, check_trace=False))
                setattr(block, name, frozen)
                count += 1
    return count


def load_prompt(torch):
    from transformers import AutoTokenizer
    if hashlib.sha256(PROMPT.encode()).hexdigest() != PROMPT_SHA:
        raise RuntimeError('Project prompt text changed.')
    try:
        tok = AutoTokenizer.from_pretrained(MODEL, local_files_only=True, trust_remote_code=False)
    except Exception as fast_error:
        print('Using the checkpoint vocabulary and merges with the slow tokenizer:', fast_error, flush=True)
        tok = AutoTokenizer.from_pretrained(MODEL, local_files_only=True, trust_remote_code=False, use_fast=False)
    ids = tok(PROMPT, add_special_tokens=False)['input_ids']
    if len(ids) != 415:
        raise ValueError(f'Expected 415 tokens, tokenizer produced {len(ids)}. No padding or truncation applied.')
    return torch.tensor([ids], dtype=torch.long), hashlib.sha256(json.dumps(ids).encode()).hexdigest()


def forward(model, tokens, cache):
    result = model.model(input_ids=tokens, past_key_values=cache, use_cache=True, return_dict=True)
    # For greedy generation only the last position needs vocabulary logits.
    return model.lm_head(result.last_hidden_state[:, -1, :]), result.past_key_values


def events(torch, model, tokens, cache):
    with torch.autograd.profiler.profile(use_cuda=False) as prof:
        logits, cache = forward(model, tokens, cache)
    names = {x.key for x in prof.key_averages()}
    vendor = sorted(n for n in names if n=='AIOFusionGroup' or n.startswith(('aio::','ampere::','ampere_aio::')))
    if not torch.isfinite(logits).all().item():
        raise ValueError('Non-finite qualification logits.')
    return logits, cache, vendor


def run(placement):
    import torch
    import transformers
    from transformers import AutoModelForCausalLM, Qwen2Config, Qwen2ForCausalLM
    from transformers.cache_utils import DynamicCache
    torch.set_num_threads(16)
    torch.set_num_interop_threads(1)
    ids, ids_hash = load_prompt(torch)
    if sys.argv[1] == 'smoke':
        conf = Qwen2Config(vocab_size=256, hidden_size=128, intermediate_size=256,
                           num_hidden_layers=1, num_attention_heads=4, num_key_value_heads=2)
        model = Qwen2ForCausalLM(conf).eval()
        sample = ids[:, :16] % 256
        original, _ = forward(model, sample, DynamicCache())
        freeze_linears(torch, model)
        changed, cache = forward(model, sample, DynamicCache())
        if not torch.allclose(original,changed,rtol=.02,atol=.02):
            raise ValueError('Small-model TorchScript numerical check failed.')
        single, _ = forward(model, sample[:, -1:], cache)
        if single.shape != (1,256) or not torch.isfinite(single).all().item():
            raise ValueError('Small-model cached decode failed.')
        print('Small-model prefill and cached decode passed, AIO mode',MODE,flush=True)
        return
    print('Loading FP32 checkpoint, AIO mode',MODE,flush=True)
    model = AutoModelForCausalLM.from_pretrained(MODEL, torch_dtype=torch.float32, local_files_only=True,
              use_safetensors=True, trust_remote_code=False, attn_implementation='eager').eval()
    if model.config.model_type!='qwen2' or len(model.model.layers)!=28:
        raise ValueError('Unexpected architecture.')
    print('Preparing 196 decoder projections',flush=True)
    if freeze_linears(torch, model)!=196:
        raise ValueError('Unexpected layer count.')
    # Warm real prefill and incremental decode shapes. Discard the entire KV cache.
    def generate(count):
        cache = DynamicCache()
        sequence = []
        start = time.perf_counter()
        token = ids
        for step in range(count):
            logits, cache = forward(model, token, cache)
            token = logits.argmax(-1,keepdim=True)
            sequence.append(token.item())
            if step == 0:
                first = time.perf_counter()
        return sequence, first-start, time.perf_counter()-start

    for _ in range(3):
        generate(4)
    if sys.argv[1]=='qualify':
        logits, cache, pre_events = events(torch,model,ids,DynamicCache())
        # The fixed next input makes the numerical comparison independent of greedy ties.
        next_logits, _, de_events = events(torch,model,ids[:,-1:],cache)
        def signature(t, phase):
            t.contiguous().float().cpu().numpy().tofile(ROOT/f'qual-{MODE}-{phase}.f32')
            return t.argmax(-1).item()
        emit('PROOF',dict(mode=MODE,prefill_events=pre_events,decode_events=de_events,
                         prefill_logits=signature(logits,"prefill"),decode_logits=signature(next_logits,"decode"),
                         prompt_ids_sha256=ids_hash,**placement))
        return
    rep = int(sys.argv[2])
    tokens, ttft, latency = generate(128)
    emit('ROW',dict(mode=MODE,backend='Ampere PyTorch AIO '+('on' if MODE else 'off'),repeat=rep,
                    precision='FP32',threads=16,prompt_tokens=ids.numel(),output_tokens=len(tokens),
                    ttft_ms=ttft*1000,prefill_tps=ids.numel()/ttft,decode_tps=127/(latency-ttft),
                    output_tps=128/latency,latency_s=latency,prompt_sha256=PROMPT_SHA,
                    prompt_ids_sha256=ids_hash,output_sha256=hashlib.sha256(json.dumps(tokens).encode()).hexdigest(),
                    torch_version=torch.__version__,transformers_version=transformers.__version__,**placement))


if __name__=='__main__':
    # Set affinity before importing torch, including when starting the warm-up.
    placement = bind()
    import torch
    with torch.no_grad():
        run(placement)
