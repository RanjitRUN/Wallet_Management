from rest_framework import status
from rest_framework.exceptions import APIException


class DomainError(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "domain_error"


class InvalidTransition(DomainError):
    default_code = "invalid_transition"


class InsufficientBalance(DomainError):
    default_code = "insufficient_balance"


class ActiveSessionExists(DomainError):
    default_code = "active_session_exists"


class Conflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_code = "conflict"
