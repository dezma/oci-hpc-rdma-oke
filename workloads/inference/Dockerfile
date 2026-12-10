FROM docker.io/library/ubuntu:24.04@sha256:9a04f13b3f80ef056361e30868593b1cfd2279fe19e4081cb93a90bf56819d6a AS build
ENV DEBIAN_FRONTEND=noninteractive MKLROOT=/opt/mkl LD_LIBRARY_PATH=/opt/mkl/lib
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl python3 python3-venv build-essential cmake ninja-build pkg-config && rm -rf /var/lib/apt/lists/*
WORKDIR /recipe
COPY fetch.py profile.json build.sh ./
RUN python3 fetch.py source /src
RUN python3 -m venv /tmp/installer && /tmp/installer/bin/pip install --no-cache-dir --prefix /opt/mkl "mkl-devel==2025.3.0" "mkl==2025.3.0" "mkl-include==2025.3.0" "onemkl-license==2025.3.0" "intel-openmp==2025.3.3" "intel-cmplr-lib-ur==2025.3.3" "tbb==2022.3.1" "tbb-devel==2022.3.1" "tcmlib==1.6.0" "umf==1.0.3"
RUN for f in /opt/mkl/lib/libmkl_*.so.2; do ln -sf "$(basename "$f")" "${f%.2}"; done
RUN bash build.sh /src /opt/engines/ggml ggml && bash build.sh /src /opt/engines/mkl mkl
FROM build AS weights
RUN python3 fetch.py model /model
FROM docker.io/library/ubuntu:24.04@sha256:9a04f13b3f80ef056361e30868593b1cfd2279fe19e4081cb93a90bf56819d6a AS runtime-base
ENV DEBIAN_FRONTEND=noninteractive LD_LIBRARY_PATH=/opt/mkl/lib OMP_DYNAMIC=FALSE MKL_DYNAMIC=FALSE OPENBLAS_NUM_THREADS=1
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-mpi4py openmpi-bin libopenmpi3t64 libucx0 libibverbs1 ibverbs-providers openssh-server openssh-client passwd libgomp1 util-linux && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_*
COPY --from=build /opt/mkl/share/doc/ /usr/share/doc/intel-runtime/
COPY --from=build /opt/engines /opt/engines
COPY --from=build /opt/mkl/lib/ /opt/mkl/lib/
RUN echo /opt/mkl/lib > /etc/ld.so.conf.d/oke-mkl.conf && ldconfig && ompi_info --param pml ucx | grep -w ucx
COPY --from=build /src/LICENSE /usr/share/doc/llama.cpp/LICENSE
COPY profile.json agent.py relay.py ssh-worker.sh /opt/oke-inference/
WORKDIR /opt/oke-inference
CMD ["sleep","infinity"]

FROM runtime-base AS runtime-only
ARG RUNTIME_PROFILE=profile.json
COPY ${RUNTIME_PROFILE} /opt/oke-inference/profile.json

FROM runtime-base AS bundled
COPY --from=weights /model /opt/model
