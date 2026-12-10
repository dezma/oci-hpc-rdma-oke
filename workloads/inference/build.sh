#!/usr/bin/env bash
# Explicit CPU features: the operator that builds this image may have an AMD CPU.
set -euo pipefail
src=$1
out=$2
flavour=$3
isa=${OKE_CPU_PROFILE:-x86-vnni}
case "$isa" in
  arm64) [[ $(uname -m) == aarch64 ]] || exit 2; cpu=(-DGGML_NATIVE=OFF);;
  x86-portable) [[ $(uname -m) == x86_64 ]] || exit 2; cpu=(-DGGML_NATIVE=OFF -DGGML_AVX=OFF -DGGML_AVX2=OFF -DGGML_AVX512=OFF -DGGML_FMA=OFF -DGGML_F16C=OFF -DGGML_BMI2=OFF -DGGML_SSE42=OFF);;
  x86-vnni) [[ $(uname -m) == x86_64 ]] || exit 2; cpu=(-DGGML_NATIVE=OFF -DGGML_AVX=ON -DGGML_AVX2=ON
      -DGGML_FMA=ON -DGGML_F16C=ON -DGGML_BMI2=ON -DGGML_AVX512=ON -DGGML_AVX512_VNNI=ON
      -DGGML_AVX512_BF16=OFF -DGGML_AVX512_VBMI=OFF -DGGML_AMX_TILE=OFF
      ) ;;
  *) echo "Unsupported CPU build profile: $isa" >&2; exit 2 ;;
esac
[[ $flavour != mkl || $isa == x86-vnni ]] || exit 2
mkdir -p "$out"
printf '%s\n' "$isa" > "$out/cpu-profile"
args=(-DCMAKE_BUILD_TYPE=Release "${cpu[@]}"
      -DBUILD_SHARED_LIBS=OFF -DGGML_RPC=ON -DGGML_RPC_RDMA=OFF -DGGML_BACKEND_DL=OFF
      -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=ON -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF -DLLAMA_BUILD_COMMIT=b1b770d90d94cad9e9ea5b993bdbc383a522fb28
      -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_MTMD=OFF -DGGML_CCACHE=OFF)
case "$flavour" in
  ggml) args+=(-DGGML_BLAS=OFF) ;;
  mkl) args+=(-DGGML_BLAS=ON -DGGML_BLAS_VENDOR=Intel10_64lp -DBLAS_INCLUDE_DIRS="$MKLROOT/include" -DCMAKE_PREFIX_PATH="$MKLROOT") ;;
  *) exit 2 ;;
esac
build="$out/build"
cmake -S "$src" -B "$build" -G Ninja "${args[@]}"
cmake --build "$build" --parallel "${BUILD_JOBS:-2}" --target llama-server ggml-rpc-server
cp "$build/bin/llama-server" "$build/bin/ggml-rpc-server" "$out/"
cp "$build/CMakeCache.txt" "$out/CMakeCache.txt"
if [[ "$flavour" == mkl ]]; then ldd "$out/llama-server" | grep -i 'libmkl' > "$out/linked-mkl.txt"; fi
rm -rf "$build"
