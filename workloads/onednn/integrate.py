"""Add a separately named backend to the pinned, unmodified llama.cpp checkout."""
import hashlib
from pathlib import Path
import re
import shutil
import sys

HERE=Path(__file__).resolve().parent


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError('Unexpected pinned source near '+old[:75])
    return source.replace(old,new)


def backend(scaffold):
    if hashlib.sha256(scaffold.encode()).hexdigest() != '9b166a067dd1a2d9b5545c83be315b8557034b428f19938211c43c2a04546ab4':
        raise ValueError('Pinned ggml registration scaffold differs.')
    tail=scaffold.split('// backend interface\n',1)[1]
    start=tail.index('static bool ggml_zendnn_adaptive_fallback_enabled()')
    end=tail.index('static bool ggml_backend_zendnn_device_supports_buft',start)
    tail=tail[:start]+'''static bool ggml_backend_zendnn_device_supports_op(ggml_backend_dev_t, const ggml_tensor *op) {
        switch (op->op) {
            case GGML_OP_NONE: case GGML_OP_RESHAPE: case GGML_OP_VIEW:
            case GGML_OP_PERMUTE: case GGML_OP_TRANSPOSE: return true;
            default: return qualifies(op);
        }
    }
'''+tail[end:]
    start=tail.index('                ggml_zendnn_compute_forward_mul_mat(ctx, node);')
    end=tail.index('            case GGML_OP_NONE:',start)
    tail=tail[:start]+'''                try {
                    ggml_onednn_compute_forward_mul_mat(ctx,node);
                } catch (const std::exception &e) {
                    std::fprintf(stderr, "oneDNN Q8_0 primitive failed: %s\\n",e.what());
                    return GGML_STATUS_FAILED;
                }
                break;
'''+tail[end:]
    tail=re.sub(r"/\*\*\n \* ZenDNN is AMD's performance library.*?\*/\n",'',tail,flags=re.DOTALL)
    tail=tail.replace('ZenDNN: AMD optimized primitives backend for GGML (optimized for AMD CPUs)',
                      'oneDNN CPU matmul for selected Q8_0 prompt projections')
    tail=tail.replace('AMD-ZENDNN-ACCEL','OKE-ONEDNN-Q8CPU').replace('zendnn','onednn').replace('ZenDNN','oneDNN-Q8')
    return (HERE/'compute.inc').read_text()+'\n'+tail


def main(root):
    ggml=root/'ggml'
    src=ggml/'src'
    dest=src/'ggml-onednn'
    dest.mkdir()
    header=(ggml/'include/ggml-zendnn.h').read_text().replace('zendnn','onednn').replace('ZENDNN','ONEDNN')
    (ggml/'include/ggml-onednn.h').write_text(header)
    (dest/'ggml-onednn.cpp').write_text(backend((src/'ggml-zendnn/ggml-zendnn.cpp').read_text()))
    shutil.copyfile(HERE/'q8.hpp',dest/'q8.hpp')
    (dest/'CMakeLists.txt').write_text('''ggml_add_backend_library(ggml-onednn ggml-onednn.cpp)
find_library(OKE_DNNL dnnl REQUIRED)
target_compile_features(ggml-onednn PRIVATE cxx_std_17)
target_link_libraries(ggml-onednn PRIVATE ${OKE_DNNL})
''')
    p=src/'CMakeLists.txt'
    match=re.search(r'(?im)^\s*ggml_add_backend\(zendnn\)[ \t]*$',p.read_text())
    if not match: raise ValueError('Could not locate ggml backend registration')
    p.write_text(replace_once(p.read_text(),match[0],match[0]+'\nggml_add_backend(ONEDNN)'))
    p=src/'ggml-backend-reg.cpp'
    reg=p.read_text()
    for line in ('#include "ggml-zendnn.h"', '        register_backend(ggml_backend_zendnn_reg());'):
        old='#ifdef GGML_USE_ZENDNN\n'+line+'\n#endif'
        reg=replace_once(reg,old,old+'\n'+old.replace('ZENDNN','ONEDNN').replace('zendnn','onednn'))
    p.write_text(reg)


if __name__=='__main__':
    main(Path(sys.argv[1]))
