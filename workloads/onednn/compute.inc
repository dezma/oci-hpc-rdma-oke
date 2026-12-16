#include "ggml-onednn.h"
#include "ggml-cpu.h"
#include "ggml-backend-impl.h"
#include "ggml-impl.h"
#include "q8.hpp"
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <unordered_map>
#include <string>
#include <unistd.h>

struct ggml_backend_onednn_context {
    q8::engine cpu{q8::engine::kind::cpu,0};
    q8::stream stream{cpu};
    std::unordered_map<const void *,std::unique_ptr<q8::Packed>> weights;
    int n_threads = GGML_DEFAULT_N_THREADS;
    bool tracing = std::getenv("OKE_Q8_PROOF") && std::strcmp(std::getenv("OKE_Q8_PROOF"),"1")==0;
    bool recorded = false;
};

static bool qualifies(const ggml_tensor *op) {
    if (op->op != GGML_OP_MUL_MAT || op->type != GGML_TYPE_F32) return false;
    const auto *w=op->src[0], *a=op->src[1];
    if (w->type != GGML_TYPE_Q8_0 || a->type != GGML_TYPE_F32 ||
        !ggml_is_contiguous(w) || !ggml_is_contiguous(a) || !ggml_is_contiguous(op) ||
        !ggml_is_matrix(w) || !ggml_is_matrix(a) || !ggml_is_matrix(op)) return false;
    const int64_t k=w->ne[0], n=w->ne[1], m=a->ne[1];
    return m>=32 && k==a->ne[0] && n==op->ne[0] && m==op->ne[1] &&
        ((k==3584 && (n==3584 || n==512 || n==4608 || n==18944 || n==37888)) ||
         (k==18944 && n==3584));
}

static void ggml_onednn_compute_forward_mul_mat(ggml_backend_onednn_context *ctx,ggml_tensor *op) {
    auto *w=op->src[0], *a=op->src[1];
    GGML_ASSERT(qualifies(op));
    const int64_t k=w->ne[0], n=w->ne[1], m=a->ne[1];
    auto pd=q8::describe(ctx->cpu,m,k,n);
    if (std::strstr(pd.impl_info_str(),"ref")!=nullptr)
        throw std::runtime_error(std::string("oneDNN selected a reference projection kernel: ")+pd.impl_info_str());
    // Scheduler copies may reuse a scratch address for different projections.
    // Only keep a packed copy when GGML owns the source as immutable model weights.
    std::unique_ptr<q8::Packed> transient;
    auto &entry=(w->buffer && ggml_backend_buffer_get_usage(w->buffer)==GGML_BACKEND_BUFFER_USAGE_WEIGHTS)
        ? ctx->weights[w->data] : transient;
    if (!entry || entry->weights.get_desc()!=pd.weights_desc())
        entry=std::make_unique<q8::Packed>(ctx->cpu,ctx->stream,pd.weights_desc(),w->data,k,n);
    q8::execute(ctx->cpu,ctx->stream,pd,*entry,static_cast<const float *>(a->data),static_cast<float *>(op->data));
    if (ctx->tracing && !ctx->recorded && m==415 && std::strncmp(w->name,"blk.",4)==0 &&
        std::strstr(w->name,".weight") && ::access("/tmp/oke-onednn-measured",F_OK)==0) {
        std::fprintf(stderr,"OKE_ONEDNN_Q8_OK m=%lld k=%lld n=%lld weight=%s impl=%s\n",
                     (long long)m,(long long)k,(long long)n,w->name,pd.impl_info_str());
        std::fflush(stderr);
        ctx->recorded=true;
    }
}
