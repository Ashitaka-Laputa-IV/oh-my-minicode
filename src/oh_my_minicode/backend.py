"""避免重复搜索工作区的组合 backend。"""

from deepagents.backends import CompositeBackend
from deepagents.backends.protocol import GlobResult, GrepResult


class FileRouteCompositeBackend(CompositeBackend):
    """组合路由；根搜索只覆盖 `/` 文件 route 一次。

    默认 backend 支持执行，`/` route 承载文件工具，所以 `CompositeBackend`
    会通过两者搜索同一棵树。根 `glob` 和 `grep` 因此只走 `/` route；
    带路径的调用仍按正常路由处理。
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
