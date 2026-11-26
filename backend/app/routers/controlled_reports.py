"""受控章节授权、预览、派送和签收核对接口。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Query
from fastapi.responses import JSONResponse

from app.services.controlled_report import controlled_delivery
from app.store import store

router = APIRouter(prefix="/api", tags=["受控报告派送"])


def _data(payload: dict[str, Any] | None = None, **query: Any) -> dict[str, Any]:
    data = dict(payload or {})
    data.update({k: v for k, v in query.items() if v is not None})
    return data


@router.get("/controlled-reports/context")
def context() -> dict[str, Any]:
    return {
        "ok": True,
        "reports": store.rows("report_gen"),
        "grants": controlled_delivery.list_chapter_grants(),
        "copies": controlled_delivery.list_copies(),
        "conflicts": controlled_delivery.list_conflicts(),
        "receipts": store.rows("report_receipts"),
        "experiments": sorted({r.get("实验编码") for r in store.rows("report_gen") if r.get("实验编码")}),
    }


@router.get("/report_dist/conflicts")
def conflicts(status: str | None = None) -> dict[str, Any]:
    items = controlled_delivery.list_conflicts(status)
    return {"ok": True, "items": items, "conflicts": items, "total": len(items)}


@router.post("/controlled-reports/scenario/seed")
def seed_scenario(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return controlled_delivery.seed_demo_scenario(reset=bool(payload.get("reset", True)))


# ---------- 授权 ----------

@router.get("/report_dist/grants")
def list_grants(principal: str | None = None, experiment_code: str | None = None,
                active_only: bool = False) -> dict[str, Any]:
    items = controlled_delivery.list_chapter_grants(principal, experiment_code, active_only)
    return {"ok": True, "items": items, "total": len(items)}


@router.post("/report_dist/grants")
def create_grant(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return controlled_delivery.grant_chapter(payload)


@router.post("/report_dist/grants/revoke")
def revoke_grant(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return controlled_delivery.revoke_chapter_grant(payload)


@router.post("/report_dist/grants/{grant_ref}/revoke")
def revoke_grant_by_id(grant_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    payload = dict(payload)
    payload.setdefault("grant_id", grant_ref)
    return controlled_delivery.revoke_chapter_grant(payload)


# ---------- 报告章节与预览 ----------

@router.get("/report_gen/chapter-catalog")
def chapter_catalog(report_id: int | None = None, report_code: str | None = None) -> dict[str, Any]:
    chapters = controlled_delivery.chapter_catalog(report_id or report_code)
    return {"ok": True, "items": chapters, "chapters": chapters}


@router.post("/report_gen/select-chapters")
def select_chapters(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    ref = payload.get("report_id") or payload.get("entry_id") or payload.get("report_code") or payload.get("报告编码")
    return controlled_delivery.select_chapters(ref, **payload)


@router.post("/report_gen/{report_ref}/select-chapters")
def select_chapters_for_report(report_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return controlled_delivery.select_chapters(report_ref, **payload)


@router.post("/report_gen/{report_ref}/build-version")
def build_version_for_report(report_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return controlled_delivery.build_version(report_ref, **payload)


@router.post("/report_gen/{report_ref}/generate-controlled")
def generate_controlled(report_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    selected = payload.get("chapters") or payload.get("selected_chapters") or payload.get("章节选择")
    built = controlled_delivery.build_version(report_ref, selected_chapters=selected, **payload)
    if not built.get("ok"):
        return built
    if payload.get("recipients") or payload.get("receivers") or payload.get("接收方"):
        result = controlled_delivery.dispatch_report(report_ref, payload)
        result["built_version"] = built.get("version")
        return result
    return built


@router.get("/report_gen/versions")
def get_version(report_code: str | None = None, report_id: int | None = None,
                version: str | int | None = None) -> dict[str, Any]:
    row = controlled_delivery.get_version(report_id or report_code, version)
    return {"ok": row is not None, "version": row, "entry": row}


@router.post("/report_dist/preview")
def preview(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    ref = payload.get("report_id") or payload.get("entry_id") or payload.get("report_code") or payload.get("报告编码")
    return controlled_delivery.preview_distribution(ref, payload)


@router.post("/controlled-reports/preview")
def controlled_preview(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return preview(payload)


# ---------- 派送副本 ----------

@router.get("/report_dist/copies")
def copies(report_code: str | None = None, receiver: str | None = None,
           batch_id: str | None = None) -> dict[str, Any]:
    items = controlled_delivery.list_copies(report_code=report_code, receiver=receiver, batch_id=batch_id)
    return {"ok": True, "items": items, "copies": items, "total": len(items)}


@router.post("/report_dist/dispatch")
def dispatch(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    ref = payload.get("report_id") or payload.get("entry_id") or payload.get("report_code") or payload.get("报告编码")
    return controlled_delivery.dispatch_report(ref, payload)


@router.post("/report_dist/distribute")
def distribute(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return dispatch(payload)


@router.post("/controlled-reports/dispatch")
def controlled_dispatch(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return dispatch(payload)


@router.get("/report_dist/copies/{copy_ref}")
def get_copy(copy_ref: str) -> dict[str, Any]:
    result = controlled_delivery.audit_copy(copy_ref)
    return result


@router.get("/report_dist/copies/{copy_ref}/open")
def open_copy(copy_ref: str, principal: str | None = Query(default=None),
              receiver: str | None = Query(default=None), role: str = Query(default="")) -> dict[str, Any]:
    result = controlled_delivery.open_copy(copy_ref, principal=principal, receiver=receiver, role=role)
    if not result.get("ok"):
        return JSONResponse(status_code=int(result.get("status_code") or 403), content=result)
    return result


@router.get("/report_dist/copies/{copy_ref}/details")
def details(copy_ref: str) -> dict[str, Any]:
    return controlled_delivery.get_delivery_details(copy_ref)


@router.post("/report_dist/copies/{copy_ref}/claim")
def claim(copy_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return controlled_delivery.claim_copy(copy_ref, **payload)


@router.post("/report_dist/copies/{copy_ref}/send")
def send(copy_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> Any:
    result = controlled_delivery.send_copy(copy_ref, **payload)
    if not result.get("ok") and result.get("status_code"):
        return JSONResponse(status_code=int(result["status_code"]), content=result)
    return result


@router.post("/report_dist/copies/{copy_ref}/withhold")
def withhold(copy_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return controlled_delivery.withhold_copy(copy_ref, **payload)


@router.post("/report_dist/copies/{copy_ref}/process")
def process(copy_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return controlled_delivery.process_pending_copy(copy_ref, **payload)


@router.post("/report_dist/copies/{copy_ref}/confirm")
def confirm(copy_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return controlled_delivery.confirm_receipt(copy_ref, **payload)


# ---------- 回执核对 ----------

@router.get("/report_dist/receipts/verify")
def verify_get(
    receipt_no: str | None = None,
    copy_id: str | None = None,
    report_code: str | None = None,
    version: str | None = None,
    receiver: str | None = None,
    chapters: str | None = Query(default=None, description="逗号分隔的章节 key/名称"),
) -> dict[str, Any]:
    payload = _data(
        receipt_no=receipt_no, copy_id=copy_id, report_code=report_code,
        version=version, receiver=receiver, chapters=chapters,
    )
    return controlled_delivery.verify_receipt(payload)


@router.post("/report_dist/receipts/verify")
def verify_post(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return controlled_delivery.verify_receipt(payload)


@router.get("/controlled-reports/receipts/verify")
def controlled_verify_get(
    receipt_no: str | None = None, copy_id: str | None = None, report_code: str | None = None,
    version: str | None = None, receiver: str | None = None, chapters: str | None = None,
) -> dict[str, Any]:
    return verify_get(receipt_no, copy_id, report_code, version, receiver, chapters)


@router.post("/controlled-reports/receipts/verify")
def controlled_verify_post(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return controlled_delivery.verify_receipt(payload)
