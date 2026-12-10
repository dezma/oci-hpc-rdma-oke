#include "q8.hpp"
#include <cmath>
#include <cstdio>
int main() {
    constexpr int m=64, k=128, n=128;
    try {
        q8::engine cpu(q8::engine::kind::cpu,0);
        q8::stream stream(cpu);
        for (const auto &dims : std::array<std::array<int,2>,5>{{
            {3584,3584},{3584,512},{3584,18944},{3584,4608},{18944,3584}
        }}) {
            auto projection=q8::describe(cpu,415,dims[0],dims[1]);
            std::printf("415 x %d x %d candidate implementation=%s\n",dims[0],dims[1],projection.impl_info_str());
            if (std::strstr(projection.impl_info_str(),"ref"))
                throw std::runtime_error("oneDNN selected a reference kernel for a Qwen projection");
        }
        auto pd=q8::describe(cpu,m,k,n);
        std::vector<float> a(m*k), reference(m*n), out(m*n);
        std::vector<uint8_t> raw(n*(k/32)*34);
        for (int i=0;i<m*k;i++) a[i]=float((i*17+i/k)%11-5)*0.25f;
        for (int col=0;col<n;col++) for (int g=0;g<k/32;g++) {
            _Float16 scale=static_cast<_Float16>((1+(col+3*g)%7)*0.0625f);
            auto *block=raw.data()+(col*(k/32)+g)*34;
            std::memcpy(block,&scale,2);
            for (int j=0;j<32;j++) {
                int8_t w=static_cast<int8_t>((j*3+g*5+col*7)%15-7);
                std::memcpy(block+2+j,&w,1);
                for(int row=0;row<m;row++)
                    reference[row*n+col]+=a[row*k+g*32+j]*float(scale)*w;
            }
        }
        q8::Packed weights(cpu,stream,pd.weights_desc(),raw.data(),k,n);
        q8::execute(cpu,stream,pd,weights,a.data(),out.data());
        for (int i=0;i<m*n;i++) {
            if (!std::isfinite(out[i]) || std::abs(out[i]-reference[i])>0.01f) {
                std::fprintf(stderr,"oneDNN numerical check failed at %d: got %g expected %g\n",i,out[i],reference[i]);
                return 1;
            }
        }
        std::printf("GROUP32_NUMERICAL_CHECK_PASSED implementation=%s\n",pd.impl_info_str());
    } catch(const std::exception &e) {
        std::fprintf(stderr,"Grouped Q8_0 CPU matmul unavailable or failed: %s\n",e.what());
        return 1;
    }
}
