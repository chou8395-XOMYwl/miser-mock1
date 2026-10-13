"""FastAPI router — registers all route modules."""
from fastapi import APIRouter
from fastapi.responses import RedirectResponse

from app.api import member_routes, share_routes, loan_routes, transaction_routes, export_routes, visualizer_routes, synthetic_routes, audit_classify_routes, audit_profile_routes, txn_identify_routes, envelope_routes

router = APIRouter()

router.include_router(member_routes.router)
router.include_router(share_routes.router)
router.include_router(loan_routes.router)
router.include_router(transaction_routes.router)
router.include_router(export_routes.router)
router.include_router(visualizer_routes.router)
router.include_router(synthetic_routes.router)
router.include_router(audit_classify_routes.router)
router.include_router(audit_profile_routes.router)
router.include_router(txn_identify_routes.router)
router.include_router(envelope_routes.router)


@router.get("/")
async def index():
    return RedirectResponse(url="/members", status_code=302)
