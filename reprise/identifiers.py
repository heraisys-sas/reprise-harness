"""Validation partagée des identifiants."""
import uuid


def canonical_uuid(value, message):
    """Rend value si c'est l'écriture canonique d'un UUID ; sinon ValueError(message)."""
    if isinstance(value, str):
        try:
            if str(uuid.UUID(value)) == value:
                return value
        except ValueError:
            pass
    raise ValueError(message)
