#!/bin/bash
set -eu
export WM_PROJECT_DIR=/usr/share/openfoam FOAM_ETC=/usr/share/openfoam/etc FOAM_FILEHANDLER=uncollated
echo "BENCH_RANK ${OMPI_COMM_WORLD_RANK:?} $(cat /run/bench/node)"
awk -v rank="$OMPI_COMM_WORLD_RANK" '/^Cpus_allowed_list:/ {print "BENCH_AFFINITY", rank, $2}' /proc/self/status
cd /tmp/case
case "$1" in
 copper) exec lmp -in in.copper -log none;;
 cavity) exec python3 -c 'import os, subprocess, time; t=time.monotonic(); subprocess.run(["icoFoam","-parallel"],check=True); print("BENCH_SOLVER_SECONDS",os.environ["OMPI_COMM_WORLD_RANK"],time.monotonic()-t,flush=True)';;
 *) exit 2;;
esac
