"""Synthetic-generator endpoints — run the generator inside the core process.

The generator CLI calls these when a core is already running on the same data
folder, so all writes go through this process's single Store and AuditWriter
(no duplicate member numbers or audit block serials, and the UI sees the new
records immediately). Each step runs on the event loop without awaiting, so UI
requests interleave only between steps, never inside one.
"""
import asyncio
import random
from typing import Literal, Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.synthetic.generator import SyntheticCoreGenerator, generate_concurrent_activity, report

router = APIRouter()


class SyntheticRun(BaseModel):
    mode: Literal["batch", "stream", "realistic", "concurrent"] = "batch"
    count: int = 3
    iterations: Optional[int] = None
    interval: float = 0.0
    seed: Optional[int] = None


@router.get("/api/synthetic/info")
async def synthetic_info(request: Request):
    return {"output_dir": str(request.app.state.store.output_dir.resolve())}


@router.post("/api/synthetic/run")
async def synthetic_run(request: Request, run: SyntheticRun):
    store = request.app.state.store

    if run.mode == "concurrent":
        counts = generate_concurrent_activity(
            store.output_dir, iterations=run.iterations or 30, seed=run.seed,
            writer=store.audit_writer,
        )
        return report(run.mode, counts)

    generator = SyntheticCoreGenerator(store)
    if run.mode == "realistic":
        rng = random.Random(run.seed)
        generator.ensure_seed_customer()
        step, total = (lambda i: generator.realistic_step(rng)), run.iterations or 20
    elif run.mode == "stream":
        step, total = generator.stream_step, run.iterations or 3
    else:
        step, total = generator.batch_step, run.count

    results = []
    for i in range(total):
        results.append(step(i))
        # Batch mode never waited between customers; keep that, but still yield to the UI.
        await asyncio.sleep(run.interval if run.mode != "batch" else 0)
        if await request.is_disconnected():  # CLI was stopped (Ctrl-C)
            break
    return report(run.mode, results)
