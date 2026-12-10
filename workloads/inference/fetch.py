"""Build-time downloads only. Verify every archive and model shard before using it."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROFILE = json.loads((ROOT / 'profile.json').read_text())

def download(url, path, sha):
    tmp = path.with_suffix('.part')
    subprocess.run(['curl','-fLsS','--retry','4','--connect-timeout','20','-o',str(tmp),url], check=True)
    with tmp.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != sha:
            raise SystemExit('Checksum mismatch: ' + path.name)
    tmp.replace(path)

def instrument(src):
    # A positive signal from the process doing the math; layer assignment alone is insufficient.
    path = src/'ggml/src/ggml-rpc/ggml-rpc.cpp'
    code = path.read_text()
    anchor = 'ggml_status status = ggml_backend_graph_compute_async(backends[device], graph);'
    if code.count(anchor) != 2:
        raise SystemExit('Unrecognized pinned RPC source; refusing to instrument')
    code = code.replace(anchor, anchor + '\n    if (status == GGML_STATUS_SUCCESS) { static const bool noted = [](){ LOG_INFO("OKE_RPC_CPU_GRAPH_OK\\n"); return true; }(); (void)noted; }')
    path.write_text(code)

if __name__ == '__main__':
    target = Path(sys.argv[2]); target.mkdir(parents=True, exist_ok=True)
    if sys.argv[1] == 'source':
        tarball=target/'source.tar.gz'
        download('https://codeload.github.com/ggml-org/llama.cpp/tar.gz/'+PROFILE['llama_commit'],tarball,PROFILE['source_sha256'])
        subprocess.run(['tar','-xzf',str(tarball),'-C',str(target),'--strip-components=1'],check=True)
        tarball.unlink()
        instrument(target)
    elif sys.argv[1] == 'model':
        base='https://huggingface.co/'+PROFILE['model']+'/resolve/'+PROFILE['model_revision']+'/'
        download(base+'LICENSE',target/'LICENSE','832dd9e00a68dd83b3c3fb9f5588dad7dcf337a0db50f7d9483f310cd292e92e')
        for name,sha in PROFILE['shards'].items(): download(base+name,target/name,sha)
    else:
        raise SystemExit('Expected source or model')
