from fastapi.staticfiles import StaticFiles


REVALIDATE_HEADERS = {"Cache-Control": "no-cache"}


class RevalidatingStaticFiles(StaticFiles):
    """Keep ETag caching while checking every page load for changed modules."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers.update(REVALIDATE_HEADERS)
        return response
