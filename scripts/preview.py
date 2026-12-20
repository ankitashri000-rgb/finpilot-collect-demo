import os,tempfile,sys
from pathlib import Path
root=Path(__file__).resolve().parents[1];sys.path.insert(0,str(root/'src/backend'))
import uvicorn
with tempfile.TemporaryDirectory(prefix='crh-browser-') as folder:
 os.environ.update(HUB_TESTING='1',O2C_DB_PATH=folder+'/db.sqlite3',BOOTSTRAP_ADMIN_PASSWORD='Local-browser-test-password-381!')
 uvicorn.run('app.main:app',host='127.0.0.1',port=8026,log_level='warning')
