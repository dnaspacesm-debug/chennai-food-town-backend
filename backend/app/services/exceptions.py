class ServiceError(Exception):
    """Base exception for application service-layer errors."""


class ResourceNotFoundError(ServiceError):
    """Raised when a requested entity does not exist."""


class ConflictError(ServiceError):
    """Raised on duplicate unique fields or conflicting state."""


class ValidationError(ServiceError):
    """Raised when input data violates business validation rules."""


class ExcelParsingError(ServiceError):
    """Raised when an uploaded Excel file cannot be parsed."""

