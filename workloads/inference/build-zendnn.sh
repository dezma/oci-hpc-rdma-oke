#!/usr/bin/env bash
set -euo pipefail
jobs=${BUILD_JOBS:-2}
export CMAKE_BUILD_PARALLEL_LEVEL="$jobs"
src=/src
python3 /recipe/mark-zendnn.py "$src/ggml/src/ggml-zendnn/ggml-zendnn.cpp"
commit=$(python3 -c "import json; print(json.load(open('/recipe/profile.json'))['llama_commit'])")
common=(
  -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=ON -DGGML_BACKEND_DL=OFF
  -DGGML_NATIVE=OFF -DGGML_AVX=ON -DGGML_AVX2=ON -DGGML_FMA=ON -DGGML_F16C=ON -DGGML_BMI2=ON
  -DGGML_AVX512=ON -DGGML_AVX512_VNNI=ON -DGGML_AVX512_BF16=OFF -DGGML_AVX512_VBMI=OFF -DGGML_AMX_TILE=OFF
  -DGGML_BLAS=OFF -DGGML_CCACHE=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF
  -DLLAMA_BUILD_TOOLS=ON -DLLAMA_BUILD_SERVER=ON -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF
  -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_MTMD=OFF "-DLLAMA_BUILD_COMMIT=$commit"
)
for engine in ggml zendnn; do
  build="/build/$engine"
  dest="/export/$engine"
  zendnn=OFF
  [[ $engine != zendnn ]] || zendnn=ON
  cmake -S "$src" -B "$build" "${common[@]}" "-DGGML_ZENDNN=$zendnn"
  if ! cmake --build "$build" --parallel "$jobs" --target llama-server; then
    if [[ -d $build/_deps ]]; then
      find "$build/_deps" -type f \( -name '*-err.log' -o -name '*-out.log' \) -exec tail -n 16 {} \; >&2
    fi
    exit 1
  fi
  mkdir -p "$dest/lib"
  cp "$build/bin/llama-server" "$dest/"
  # Keep the loader names (including SONAME symlinks), plus transitive AMD dependencies.
  find "$build/bin" -maxdepth 1 -name '*.so*' -exec cp -a -t "$dest/lib" {} +
  if [[ $engine == zendnn ]]; then
    install="$build/_deps/zendnn-prefix/build/install"
    test -d "$install/zendnnl/lib"
    find "$install" \( -type f -o -type l \) -name '*.so*' -exec cp -a -t "$dest/lib" {} +
    test -e "$dest/lib/libzendnnl.so"
  fi
  echo x86-vnni > "$dest/cpu-profile"
done
