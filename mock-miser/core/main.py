import sys
from pathlib import Path

# Allow "from shared.dmsii import ..." when running from core/
sys.path.insert(0, str(Path(__file__).parent.parent))

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from contextlib import asynccontextmanager

from app.config import PORT, HOST, DATA_DIR, OUTPUT_DIR
from app.dmsii.store import Store

_HERE = Path(__file__).parent


@asynccontextmanager
async def lifespan(app: FastAPI):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    store = Store(OUTPUT_DIR)
    store.load()
    app.state.store = store
    yield
    store.close()


app = FastAPI(title="Mock Core", lifespan=lifespan)

app.mount("/static", StaticFiles(directory=str(_HERE / "static")), name="static")

from app.api.router import router
app.include_router(router)


if __name__ == "__main__":
    uvicorn.run("main:app", host=HOST, port=PORT, reload=True)
