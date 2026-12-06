"""Shell backend that rejects high-risk commands before execution."""

from deepagents.backends import CompositeBackend, LocalShellBackend
from deepagents.backends.protocol import ExecuteResponse, GrepResult

from oh_my_minicode.policy import PolicyDenied, check_command


class PolicyBackend(LocalShellBackend):
    """Local shell backend with a best-effort command policy."""

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        reason = check_command(command, self.cwd)
        if reason:
            raise PolicyDenied(reason)
        return super().execute(command, timeout=timeout)


class PolicyCompositeBackend(CompositeBackend):
    """Composite router that avoids searching the file tree twice."""

    def _file_route(self):
        return self.routes.get("/")

    def glob(self, pattern: str, path: str | None = None):
        route = self._file_route()
        if route is not None and path in (None, "/"):
            return route.glob(pattern, "/")
        return super().glob(pattern, path)

    async def aglob(self, pattern: str, path: str | None = None):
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
    ):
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
    ):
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
