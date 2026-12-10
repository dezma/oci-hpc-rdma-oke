"""Prepare identical local case files on each participating worker."""
import math
import os
from pathlib import Path
import subprocess
import sys


def prepare(app, factor, ranks, steps, root, partition="stripes"):
    root.mkdir()
    def foam(path, body, cls='dictionary'):
        p = root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f'FoamFile {{ version 2.0; format ascii; class {cls}; object {p.name}; }}\n' + body + '\n')
    if app == 'copper':
        (root/'in.copper').write_text(f'''units metal
atom_style atomic
boundary p p p
lattice fcc 3.615
region box block 0 {24*factor} 0 24 0 24
create_box 1 box
create_atoms 1 box
mass 1 63.546
pair_style eam
pair_coeff * * /usr/share/lammps/potentials/Cu_u3.eam
velocity all create 300 314159 mom yes rot no dist gaussian
fix dynamics all nve
timestep 0.001
thermo {steps}
thermo_style custom step atoms temp etotal
run {steps}
''')
        return
    assert app == 'cavity'
    foam('system/blockMeshDict', f'''convertToMeters 1;
vertices ((0 0 0) ({factor} 0 0) ({factor} 1 0) (0 1 0) (0 0 0.01) ({factor} 0 0.01) ({factor} 1 0.01) (0 1 0.01));
blocks (hex (0 1 2 3 4 5 6 7) ({128*factor} 128 1) simpleGrading (1 1 1));
edges ();
boundary (lid {{ type wall; faces ((3 7 6 2)); }}
walls {{ type wall; faces ((0 1 5 4) (1 2 6 5) (0 4 7 3)); }}
frontBack {{ type empty; faces ((0 3 2 1) (4 5 6 7)); }});
mergePatchPairs ();''')
    foam('constant/transportProperties','nu [0 2 -1 0 0 0 0] 0.01;')
    for field, cls, dims, internal, wall, lid in [
        ('U','volVectorField','0 1 -1 0 0 0 0','(0 0 0)','fixedValue; value uniform (0 0 0);','fixedValue; value uniform (1 0 0);'),
        ('p','volScalarField','0 2 -2 0 0 0 0','0','zeroGradient;','zeroGradient;')]:
        foam('0/'+field,f'dimensions [{dims}]; internalField uniform {internal}; boundaryField {{ lid {{ type {lid} }} walls {{ type {wall} }} frontBack {{ type empty; }} }}',cls)
    foam('system/controlDict', f'application icoFoam; startFrom startTime; startTime 0; stopAt endTime; endTime {steps*0.0005:.6f}; deltaT 0.0005; writeControl timeStep; writeInterval {steps+1}; runTimeModifiable no;')
    foam('system/fvSchemes','ddtSchemes {default Euler;} gradSchemes {default Gauss linear;} divSchemes {default none; div(phi,U) Gauss linear;} laplacianSchemes {default Gauss linear corrected;} interpolationSchemes {default linear;} snGradSchemes {default corrected;} fluxRequired {default no; p;}')
    foam('system/fvSolution','solvers {p {solver PCG; preconditioner DIC; tolerance 1e-06; relTol 0.05;} pFinal {$p; relTol 0;} U {solver smoothSolver; smoother symGaussSeidel; tolerance 1e-06; relTol 0;}} PISO {nCorrectors 2; nNonOrthogonalCorrectors 0; pRefCell 0; pRefValue 0;}')
    nx, ny = ranks, 1
    if partition == 'balanced':
        choices = [(x, ranks//x) for x in range(1,ranks+1) if ranks%x == 0
                   and 128*factor >= x and 128 >= ranks//x]
        nx, ny = min(choices, key=lambda xy: abs(math.log(factor*xy[1]/xy[0])))
        print('BENCH_PARTITION balanced', nx, ny, flush=True)
    foam('system/decomposeParDict', f'numberOfSubdomains {ranks}; method simple; simpleCoeffs {{ n ({nx} {ny} 1); delta 0.001; }}')
    env = dict(os.environ, WM_PROJECT_DIR='/usr/share/openfoam', FOAM_ETC='/usr/share/openfoam/etc', FOAM_FILEHANDLER='uncollated')
    for cmd in ['blockMesh','decomposePar']:
        subprocess.run([cmd],cwd=root,env=env,check=True)


if __name__ == '__main__':
    prepare(sys.argv[1], *map(int,sys.argv[2:5]), Path('/tmp/case'), sys.argv[5] if len(sys.argv)>5 else 'stripes')
