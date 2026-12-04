class AppError(Exception):
    """Base application exception following Section 12 error shape."""

    def __init__(
        self,
        code: str,
        message: str,
        detail: str = "",
        status_code: int = 400,
    ) -> None:
        self.code = code
        self.message = message
        self.detail = detail or message
        self.status_code = status_code
        super().__init__(message)


class NotFoundError(AppError):
    def __init__(self, resource: str, key: str) -> None:
        super().__init__(
            code="NOT_FOUND",
            message=f"{resource} '{key}' was not found.",
            detail="Verify the identifier; unknown identifiers are never silently substituted.",
            status_code=404,
        )


class ForbiddenError(AppError):
    def __init__(self, permission: str, holder: str) -> None:
        super().__init__(
            code="FORBIDDEN",
            message=f"Caller lacks permission: {permission}.",
            detail=f"Required role: {holder}.",
            status_code=403,
        )


class ConflictError(AppError):
    def __init__(self, code: str, message: str, detail: str) -> None:
        super().__init__(code=code, message=message, detail=detail, status_code=409)


class LLMUnavailableError(AppError):
    def __init__(self, detail: str = "AI service unavailable; preserved for manual review.") -> None:
        super().__init__(
            code="AI_UNAVAILABLE",
            message="AI processing is currently unavailable.",
            detail=detail,
            status_code=503,
        )
