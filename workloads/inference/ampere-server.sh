#!/bin/bash
# Separate model server and measurement client used by the Arm and OpenVINO pairs.
set -euo pipefail
trial=/trial
stage='locating the server and staged model'
startup_error() {
    local message="Server startup failed while $stage (exit $1, launcher line $2)."
    printf '%s\n' "$message" >&2
    printf '%s\n' "$message" > "$trial/failed.tmp" && mv "$trial/failed.tmp" "$trial/failed"
}
trap 'startup_error "$?" "$LINENO"' ERR
backend=$1
threads=$2
model=$trial/$3
# The upstream OpenVINO binary resolves shared libraries from its image working directory.
if [[ $backend != openvino ]]; then cd "$trial"; fi
if [[ $backend == ggml ]]; then
    server=/opt/engines/ggml/llama-server
elif [[ $backend == openvino && -x ./llama-server ]]; then
    server=./llama-server
else
    server=$(command -v llama-server || true)
    if [[ -z $server ]]; then
        server=$(find / -xdev \( -name llama-server -o -name llama-server.aio \) -type f -executable -print -quit 2>/dev/null || true)
    fi
fi
test -x "$server"
test -f "$model"
extra=()
if [[ $backend == openvino ]]; then
    export GGML_OPENVINO_DEVICE=CPU GGML_OPENVINO_PROFILING=0 ONEDNN_VERBOSE=0 HOME=/tmp
    export GGML_OPENVINO_CPU_CONFIG="INFERENCE_NUM_THREADS=$threads,ENABLE_CPU_PINNING=NO"
else
    extra+=(-ngl 0)
fi
stage='reading the server version and options'
"$server" --version > "$trial/version" 2>&1
"$server" --help > "$trial/help" 2>&1
if grep -q -- '--cache-ram' "$trial/help"; then extra+=(--cache-ram 0); fi
if grep -q -- '--no-webui' "$trial/help"; then extra+=(--no-webui); fi
stage='publishing the server PID and available CPUs'
echo "$$" > "$trial/server.pid"
if [[ $backend == openvino ]] && ! command -v taskset >/dev/null; then
    touch "$trial/pin-from-client"
fi
awk '/^Cpus_allowed_list:/ {print $2}' /proc/self/status > "$trial/allowed.tmp"
mv "$trial/allowed.tmp" "$trial/allowed"
while [[ ! -f "$trial/mask" ]]; do sleep 0.2; done
export OMP_NUM_THREADS="$threads" MKL_NUM_THREADS="$threads" OMP_DYNAMIC=FALSE MKL_DYNAMIC=FALSE OPENBLAS_NUM_THREADS=1
stage='applying the selected CPU affinity'
if [[ ! -f "$trial/pin-from-client" ]]; then taskset -pc "$(cat "$trial/mask")" "$$"; fi
awk '/^Cpus_allowed_list:/ {print $2}' /proc/self/status > "$trial/actual.tmp"
mv "$trial/actual.tmp" "$trial/actual"
stage='starting llama-server'
exec "$server" -m "$model" --host 127.0.0.1 --port 8080 -np 1 -c 2048 -b 512 -ub 512 -t "$threads" -tb "$threads" "${extra[@]}"
