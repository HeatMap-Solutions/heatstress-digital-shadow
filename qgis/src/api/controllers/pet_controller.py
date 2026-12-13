import logging
from typing import Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from src.api.requests.placed_objects_request import PlacedObjectsRequest
from src.services.local_pet_service import LocalPETService
from src.services import pet_places
from src.configs.refinement import AREAS
from src.services.pet_refinement import InvalidPilotSession, RefinementBusy, UnavailablePlace, processing_status, refine, place_session, refine_place, update_place_trees
from src.utils.pet_publication import PILOT_BASELINE, session_directory

router = APIRouter()


@router.get("/status")
def get_status(session_id: Optional[str] = None):
    """Polled by the frontend loading indicator (via the backend's /processing-status)."""
    return processing_status(session_id)


@router.get("/places")
def search_places(q: str, session_id: Optional[str] = None):
    place_session(session_id)
    return pet_places.search(q)


@router.get("/places/{place_id}")
def preview_place(place_id: str, session_id: Optional[str] = None):
    _, baseline = place_session(session_id)
    try:
        return pet_places.resolve(place_id, baseline)
    except pet_places.UnknownPlace as error:
        raise HTTPException(404, detail=str(error)) from error


@router.post("/refine/{area_id}")
def refine_area(area_id: str, session_id: Optional[str] = None):
    if area_id not in AREAS and not area_id.startswith('place-'):
        raise HTTPException(404, detail="Unknown refinement area")
    try:
        if area_id in AREAS:
            return refine(area_id, session_id)
        return refine_place(area_id, session_id)
    except RefinementBusy:
        return JSONResponse(status_code=202, content={"status": "processing", "area_id": area_id})
    except pet_places.UnknownPlace as error:
        raise HTTPException(404, detail=str(error)) from error
    except (InvalidPilotSession, UnavailablePlace) as error:
        raise HTTPException(400, detail=str(error)) from error
    except Exception as error:
        logging.getLogger(__name__).exception("PET refinement failed for %s", area_id)
        return JSONResponse(status_code=500, content={
            "status": "failed", "area_id": area_id,
            "detail": "PET refinement failed. The active map was preserved.",
        })


@router.post("/update")
def update_pet_scenario(req: PlacedObjectsRequest, session_id: Optional[str] = None):
    """Recalculate the 3 x 3 wind cells around placed or changed objects for this session."""
    try:
        return update_place_trees(req.points, session_id)
    except RefinementBusy as error:
        raise HTTPException(409, detail="A map update is already processing. Try again.") from error
    except InvalidPilotSession:
        if (session_directory(session_id)/PILOT_BASELINE).is_file():
            raise HTTPException(409, detail="Use a place-search session for mixed-resolution tree edits")
        return LocalPETService().update(req.points, session_id)
