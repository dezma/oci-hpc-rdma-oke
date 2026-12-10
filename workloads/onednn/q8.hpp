#pragma once
#include <oneapi/dnnl/dnnl.hpp>
#include <array>
#include <cstdint>
#include <cstring>
#include <memory>
#include <stdexcept>
#include <vector>

// GGUF Q8_0 stores one little-endian fp16 scale followed by 32 signed bytes.
namespace q8 {
using namespace dnnl;
using dtype = memory::data_type;
constexpr int group = 32;
constexpr size_t block_bytes = 34;

inline matmul::primitive_desc describe(const engine &cpu, int64_t m, int64_t k, int64_t n) {
    memory::desc src({m,k}, dtype::bf16, {k,1});
    memory::desc weights({k,n}, dtype::s8, memory::format_tag::any);
    memory::desc dst({m,n}, dtype::f32, {n,1});
    primitive_attr attr;
    attr.set_scales(DNNL_ARG_WEIGHTS, 3, {group,1}, dtype::f32);
    attr.set_fpmath_mode(fpmath_mode::bf16, true);
    return matmul::primitive_desc(cpu,src,weights,dst,attr);
}

struct Packed {
    memory weights;
    memory scales;
    Packed(const engine &cpu, stream &stream, const memory::desc &layout, const void *raw,
           int64_t k, int64_t n) :
        weights(layout,cpu), scales({{n,k/group},dtype::f32,{1,n}},cpu) {
        if (k % group) throw std::invalid_argument("unblocked Q8_0 row");
        std::vector<int8_t> data(k*n);
        auto *sf = static_cast<float *>(scales.get_data_handle());
        const auto *bytes = static_cast<const uint8_t *>(raw);
        for (int64_t col=0; col<n; ++col) {
            for (int64_t g=0; g<k/group; ++g) {
                const auto *block = bytes + (col*(k/group)+g)*block_bytes;
                _Float16 scale;
                static_assert(sizeof(scale)==2);
                std::memcpy(&scale,block,2);
                sf[g*n+col] = static_cast<float>(scale);
                std::memcpy(data.data()+col*k+g*group,block+2,group);
            }
        }
        memory plain({{k,n},dtype::s8,{1,k}},cpu,data.data());
        reorder(plain,weights).execute(stream,plain,weights);
        stream.wait();
    }
};

inline void execute(const engine &cpu, stream &stream, const matmul::primitive_desc &pd,
                    const Packed &packed, const float *src, float *dst) {
    const auto shape = pd.src_desc().get_dims();
    memory input({shape,dtype::f32,{shape[1],1}},cpu,const_cast<float *>(src));
    memory a(pd.src_desc(),cpu);
    reorder(input,a).execute(stream,input,a);
    memory c(pd.dst_desc(),cpu,dst);
    matmul(pd).execute(stream,{{DNNL_ARG_SRC,a},{DNNL_ARG_WEIGHTS,packed.weights},
        {DNNL_ARG_ATTR_SCALES|DNNL_ARG_WEIGHTS,packed.scales},{DNNL_ARG_DST,c}});
    stream.wait();
}
}
