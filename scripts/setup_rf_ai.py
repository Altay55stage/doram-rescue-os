"""Install the explicit pinned RF research runtime without changing UHD deps."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.request import Request, urlopen
import venv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'services/signal-processing'))
from pretrained_rf import MODEL_NAME, MODEL_SHA256, MODEL_URL, SOURCE_COMMIT


def main():
    directory = ROOT/'models/torchsig'
    directory.mkdir(parents=True, exist_ok=True)
    model = directory/MODEL_NAME
    if not model.is_file() or hashlib.sha256(model.read_bytes()).hexdigest() != MODEL_SHA256:
        with urlopen(Request(MODEL_URL, headers={'User-Agent':'DORaM-research-setup/1'}), timeout=45) as response:
            data = response.read(6*1024*1024+1)
        if len(data)>6*1024*1024 or hashlib.sha256(data).hexdigest()!=MODEL_SHA256:
            raise ValueError('Downloaded RF model checksum mismatch')
        model.write_bytes(data)
    runtime = ROOT/'.venv-ai'
    if not (runtime/'bin/python').exists():
        venv.create(runtime, with_pip=True)
    python = runtime/'bin/python'
    subprocess.run([str(python),'-m','pip','install','-r',str(ROOT/'requirements-ai.txt')],check=True)
    versions = subprocess.check_output([str(python),'-c',
        'import json,torch,ultralytics,cv2;print(json.dumps(dict(torch=torch.__version__,ultralytics=ultralytics.__version__,opencv=cv2.__version__)))'],text=True)
    manifest = {'model':MODEL_NAME,'model_sha256':MODEL_SHA256,'source_url':MODEL_URL,
                'source_commit':SOURCE_COMMIT,'source_license':'MIT',
                'checkpoint_and_framework_license':'AGPL-3.0','runtime_verified':True,
                'versions':json.loads(versions.splitlines()[-1]),'training_mode':'SIMULATED',
                'field_validated':False,'scope':'RF_EVENT_REGION','human_probability':None}
    (directory/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    # Retain the dependency's actual licence and installed versions alongside
    # the checksum manifest. No licences are inferred from the source repo.
    installed = next((runtime/'lib').glob('python*/site-packages/ultralytics-*.dist-info/licenses/LICENSE'))
    shutil.copyfile(installed, directory/'LICENSE-framework-AGPL-3.0.txt')
    lock = subprocess.check_output([str(python),'-m','pip','freeze'],text=True)
    (directory/'runtime-lock.txt').write_text(lock)
    print(json.dumps(manifest,indent=2))


if __name__=='__main__':
    main()
