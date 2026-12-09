"""Owned, reusable compound libraries with bounded binary upload chunks."""
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field
from starlette.concurrency import run_in_threadpool
from sable_runtime.contracts import Contract
from sable_runtime.libraries import LibraryConflict, settings
from .agent_campaigns import configured_service


class ImportInput(Contract):
    name: str = Field(min_length=1, max_length=200)
    filename: str = Field(min_length=1, max_length=200)
    size_bytes: int = Field(gt=0, strict=True)
    smiles_column: str = Field(default='', max_length=200)
    id_column: str = Field(default='', max_length=200)
    worksheet: str = Field(default='', max_length=200)


def make_router(user_dependency, service_dependency=configured_service):
    router = APIRouter(prefix='/v2/libraries', tags=['compound-libraries'])

    def invoke(function, *args):
        try:
            return function(*args)
        except PermissionError:
            raise HTTPException(404, 'Library not found') from None
        except LibraryConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.get('/settings')
    def limits(user=Depends(user_dependency)):
        return settings()

    @router.post('', status_code=201)
    def create(payload: ImportInput, user=Depends(user_dependency), service=Depends(service_dependency)):
        options = {key: value for key, value in {'smiles_column': payload.smiles_column, 'id_column': payload.id_column,
                                              'worksheet': payload.worksheet}.items() if value}
        return invoke(service.libraries.create, str(user.id), payload.name, payload.filename, payload.size_bytes, options)

    @router.get('')
    def list_libraries(before: str | None = None, limit: int = Query(default=25, ge=1, le=100),
                       user=Depends(user_dependency), service=Depends(service_dependency)):
        return invoke(service.libraries.list, str(user.id), before, limit)

    @router.get('/{library_id}')
    def get(library_id: str, user=Depends(user_dependency), service=Depends(service_dependency)):
        return invoke(service.libraries.get, library_id, str(user.id))

    @router.put('/{library_id}/content')
    async def upload(library_id: str, request: Request, offset: int = Query(ge=0),
                     user=Depends(user_dependency), service=Depends(service_dependency)):
        # Check ownership before consuming request data. Proxy limits need only accommodate a chunk.
        await run_in_threadpool(invoke, service.libraries.get, library_id, str(user.id))
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > settings()['chunk_bytes']:
                raise HTTPException(413, 'Upload a smaller chunk')
            data.extend(chunk)
        return await run_in_threadpool(invoke, service.libraries.upload, library_id, str(user.id), offset, bytes(data))

    @router.post('/{library_id}/complete', status_code=202)
    def complete(library_id: str, user=Depends(user_dependency), service=Depends(service_dependency)):
        return invoke(service.libraries.complete, library_id, str(user.id))

    @router.post('/{library_id}/cancel')
    def cancel(library_id: str, user=Depends(user_dependency), service=Depends(service_dependency)):
        return invoke(service.libraries.control, library_id, str(user.id), 'cancel')

    @router.post('/{library_id}/retry', status_code=202)
    def retry(library_id: str, user=Depends(user_dependency), service=Depends(service_dependency)):
        return invoke(service.libraries.control, library_id, str(user.id), 'retry')

    @router.get('/{library_id}/compounds')
    def compounds(library_id: str, after: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=100),
                  user=Depends(user_dependency), service=Depends(service_dependency)):
        return invoke(service.libraries.page, library_id, str(user.id), after, limit)

    @router.get('/{library_id}/records')
    def records(library_id: str, after: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=100),
                user=Depends(user_dependency), service=Depends(service_dependency)):
        return invoke(service.libraries.page, library_id, str(user.id), after, limit, True)

    return router
