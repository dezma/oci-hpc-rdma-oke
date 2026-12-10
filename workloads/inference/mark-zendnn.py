"""Record a single successful, prompt-sized Q8_0 operation during the timed request."""
from pathlib import Path
import sys

ANCHOR = '    return true;\n}\n\nstatic bool ggml_zendnn_gemm('
TRACE = r'''    if constexpr (std::is_same_v<TA, block_q8_0>) {
        if (n >= 128) {
            static std::atomic<bool> recorded{false};
            if (!recorded.load(std::memory_order_relaxed) &&
                ::access("/tmp/oke-zendnn-measured", F_OK) == 0 &&
                !recorded.exchange(true)) {
                GGML_LOG_INFO("OKE_Q8_PREFILL_MATMUL_OK batch=%lld\n", (long long) n);
            }
        }
    }
'''
def instrument(path):
    source = path.read_text()
    if source.count(ANCHOR) != 1 or 'status != zendnnl::error_handling::status_t::success' not in source.split(ANCHOR)[0][-300:]:
        raise ValueError('Unexpected pinned ZenDNN matmul implementation')
    path.write_text('#include <atomic>\n#include <unistd.h>\n' + source.replace(ANCHOR, TRACE + ANCHOR))

if __name__ == '__main__':
    instrument(Path(sys.argv[1]))
