"""Composite backend that avoids searching the workspace twice."""

from deepagents.backends import CompositeBackend
from deepagents.backends.protocol import GlobResult, GrepResult


class FileRouteCompositeBackend(CompositeBackend):
    """Composite router whose root searches cover the `/` file route once.

    The default backend is shell-capable and the `/` route serves file tools, so
    `CompositeBackend` would search the same tree through both. Root `glob` and
    `grep` therefore go to the `/` route only; path-scoped calls keep the normal
    routing.
    """

    def _file_route(self):
        return self.routes.get("/")

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        route = self._file_route()
        if route is not None and path in (None, "/"):
            return route.glob(pattern, "/")
        return super().glob(pattern, path)

    async def aglob(self, pattern: str, path: str | None = None) -> GlobResult:
        route = self._file_route()
        if route is not None and path in (None, "/"):
            return await route.aglob(pattern, "/")
        return await super().aglob(pattern, path)

    def grep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
    ) -> GrepResult:
        route = self._file_route()
        if route is not None and path in (None, "/"):
            result = route.grep(pattern, "/", glob)
            if (
                max_count is not None
                and result.matches is not None
                and len(result.matches) > max_count
            ):
                return GrepResult(
                    error=result.error,
                    matches=result.matches[:max_count],
                    truncated=True,
                )
            return result
        return super().grep(pattern, path, glob, max_count=max_count)

    async def agrep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
    ) -> GrepResult:
        route = self._file_route()
        if route is not None and path in (None, "/"):
            result = await route.agrep(pattern, "/", glob)
            if (
                max_count is not None
                and result.matches is not None
                and len(result.matches) > max_count
            ):
                return GrepResult(
                    error=result.error,
                    matches=result.matches[:max_count],
                    truncated=True,
                )
            return result
        return await super().agrep(pattern, path, glob, max_count=max_count)
