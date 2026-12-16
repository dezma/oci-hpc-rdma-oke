"""Build matched upstream engines and mark the first successful ZenDNN matmul."""
import os
from pathlib import Path
import subprocess
import sys

engine = sys.argv[1]
if engine not in ('zendnn', 'baseline'):
    raise SystemExit('Choose baseline or zendnn.')
if engine == 'zendnn':
    if os.uname().machine != 'x86_64':
        raise SystemExit('Use a native x86_64 builder for ZenDNN.')
    source, = Path('/src/ggml/src').rglob('ggml-zendnn.cpp')
    text = source.read_text()
    anchor = '    return true;\n}\n\nstatic bool ggml_zendnn_gemm('
    if text.count(anchor) != 1:
        raise RuntimeError('Unrecognized ZenDNN matmul implementation.')
    source.write_text(text.replace(anchor, '    static const bool noted = []() { GGML_LOG_INFO("OKE_ZENDNN_MATMUL_OK\\n"); return true; }();\n    (void)noted;\n' + anchor))
subprocess.run(['cmake', '-S', '/src', '-B', '/opt/oke', '-G', 'Ninja',
                '-DCMAKE_BUILD_TYPE=Release', '-DGGML_NATIVE=OFF', '-DGGML_BLAS=OFF',
                '-DGGML_ZENDNN=' + ('ON' if engine == 'zendnn' else 'OFF'),
                '-DLLAMA_BUILD_TESTS=OFF', '-DLLAMA_BUILD_SERVER=OFF'], check=True)
subprocess.run(['cmake', '--build', '/opt/oke', '--target', 'llama-bench', '--parallel', '2'], check=True)
