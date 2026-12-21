"""Install the tested 64-bit Pi dependencies in a dedicated directory as pi.
Run with ~/.venvs/smartcar/bin/python, from a folder with movenet.tflite.
"""
import argparse
from hashlib import sha256
from pathlib import Path
import tempfile
import os
import subprocess
import sys
import shutil

DEST = Path.home()/'.local/share/smartcar/movenet'
EXPECTED = 'd4489f89e6bd6777a8b9a1a16189832131f84ff90d82fae729e670b84d7948dd'
LITERT = 'ai-edge-litert==2.4.1 --hash=sha256:ba60ba4983693f8b987dd265bc79c08c38f8212cfb79334d5ed4ca425054a7c0'


def check(root):
    model = root/'movenet.tflite'
    if sha256(model.read_bytes()).hexdigest()!=EXPECTED:
        raise ValueError('MoveNet checksum mismatch')
    probe = """
from ai_edge_litert.interpreter import Interpreter
import numpy as np
model=Interpreter(model_path='movenet.tflite', num_threads=2)
i=model.get_input_details()[0]
model.resize_tensor_input(i['index'], [1,160,224,3])
model.allocate_tensors()
model.set_tensor(i['index'],np.zeros((1,160,224,3),np.uint8))
model.invoke()
if model.get_tensor(model.get_output_details()[0]['index']).shape!=(1,6,56):
    raise ValueError('Unexpected MoveNet output')
"""
    subprocess.run([sys.executable,'-c',probe],cwd=root,check=True,
                   env=dict(os.environ,PYTHONPATH=str(root/'runtime'),OPENBLAS_NUM_THREADS='1'))


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--reuse-tested-runtime',action='store_true')
    args=parser.parse_args()
    if os.getuid()==0 or sys.version_info[:2]!=(3,13) or os.uname().machine!='aarch64':
        raise SystemExit('Use the SmartCar Python 3.13 environment as pi on ARM64.')
    os.umask(0o077)
    if DEST.exists():
        check(DEST)
        print('Existing model verified')
        return
    DEST.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DEST.parent) as tmp:
        stage=Path(tmp)/'model'
        stage.mkdir()
        shutil.copyfile('movenet.tflite',stage/'movenet.tflite')
        runtime=stage/'runtime'
        if args.reuse_tested_runtime:
            shutil.copytree('runtime',runtime,ignore=shutil.ignore_patterns('__pycache__'))
        else:
            req=Path(tmp)/'litert.txt'
            req.write_text(LITERT+'\n')
            pip=[sys.executable,'-m','pip','install','--only-binary=:all:','--no-deps',
                 '--index-url','https://pypi.org/simple','--target',str(runtime)]
            subprocess.run(pip+['--require-hashes','-r',str(req)],check=True)
            subprocess.run(pip+['backports.strenum==1.2.8'],check=True)
        check(stage)
        stage.rename(DEST)
    print('MoveNet ready:',DEST)


if __name__=='__main__':
    main()
