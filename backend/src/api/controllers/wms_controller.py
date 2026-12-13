from uuid import UUID

from fastapi import Response
from src.api.controllers import AbstractServerController
from src.api.models import WMSParams
from src.api.requests import WMSRequest
from src.api.session import get_session_folder

class WMSController(AbstractServerController):
    """
    Controller speialized for WMS requests (GetMap, GetFeatureInfo, etc.).
    """

    async def get_wms(
        self,
        params: WMSParams,
        session_id: str = "starting-map"
    ) -> Response:
        """
        Constructs the necessary WMS ServerRequest based on user input and fetches the data.
        """
        
        path = "wms"
        revision = params.PET_REVISION
        if revision and session_id:
            try:
                canonical = str(UUID(session_id))
            except ValueError:
                canonical = None
            if canonical == session_id and (get_session_folder(canonical)/f"map-{revision}.qgz").is_file():
                path = f"revision/{revision}/wms"

        wms_request = WMSRequest(**params.model_dump(exclude_none=True, exclude={"PET_REVISION"}))

        return await self.get_resource(
            request_data=wms_request,
            session_id=session_id,
            path=path
        )
