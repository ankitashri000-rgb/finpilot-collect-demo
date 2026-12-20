"""Compatibility entry point; the production server is the FastAPI ASGI application."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent/'src/backend'))
from app.main import app
if __name__=='__main__':
    import uvicorn
    uvicorn.run(app,host='0.0.0.0',port=8000)
