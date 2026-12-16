ARG BASE_IMAGE=docker.io/library/debian:bookworm-slim
FROM ${BASE_IMAGE}
RUN apt-get update && apt-get install -y --no-install-recommends lammps lammps-data openfoam openmpi-bin libopenmpi3 libucx0 ucx-utils ibverbs-providers rdma-core openssh-client openssh-server passwd python3 iproute2 && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_* && test -s /usr/share/lammps/potentials/Cu_u3.eam && command -v lmp && command -v icoFoam && command -v decomposePar && ompi_info --param pml ucx | grep -w ucx
COPY case.py worker.sh rank.sh /opt/science/
RUN chmod 755 /opt/science/*.sh
