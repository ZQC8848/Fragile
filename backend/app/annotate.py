"""REST endpoints for the Console's Annotate -> Tension page (task5-m4-work.md P4; ml/annotate/tension_store.py).

  GET  /api/annotate/tension/sets                     the task sets and the rubric
  GET  /api/annotate/tension/sets/{set}?rater=<code>  the set in this rater's order, with what they have rated
  POST /api/annotate/tension/sets/{set}/ratings       append one rating (409 if this rater already rated it)
  GET  /annotate                                      the minimal rating page (app/static/annotate.html)

Only the player-visible packet is ever served: never the hidden stratification fields, the declared tension,
an LLM score, or another rater's rating.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from ml.annotate import tension_store as store

router = APIRouter(prefix="/api/annotate/tension")
#: the page itself, outside the API prefix
page_router = APIRouter()
PAGE = Path(__file__).parent / "static" / "annotate.html"

#: the folder the store reads; a test points it at a temporary directory
ROOT = {"dir": store.ANNOT_DIR}

STATUS = {"no_set": 404, "no_item": 404, "already_rated": 409}


def _fail(e: store.RatingError) -> HTTPException:
    return HTTPException(STATUS.get(e.code, 400), {"code": e.code, "message": str(e)})


@router.get("/sets")
async def sets() -> dict[str, Any]:
    root = ROOT["dir"]
    out = []
    for name in store.list_sets(root):
        task = store.load_set(name, root)
        out.append({"set": name, "items": len(task["items"]), "rubric_version": task.get("rubric_version")})
    return {"sets": out, "rubric": store.RUBRIC}


@router.get("/sets/{name}")
async def rater_set(name: str, rater: str) -> dict[str, Any]:
    try:
        return store.rater_view(name, rater, ROOT["dir"])
    except store.RatingError as e:
        raise _fail(e) from None


@router.post("/sets/{name}/ratings")
async def rate(name: str, body: dict[str, Any]) -> dict[str, Any]:
    try:
        rec = store.add_rating(name, body, ROOT["dir"])
    except store.RatingError as e:
        raise _fail(e) from None
    # echo back only what the rater submitted, never anything aggregated
    return {"ok": True, "item_id": rec["item_id"], "created": rec["created"]}


@page_router.get("/annotate", include_in_schema=False)
async def page() -> FileResponse:
    return FileResponse(PAGE, media_type="text/html")
