from ..models import Integration
from .base import ConnectorError, OAuthConnector
from .gcal import GCalConnector
from .gmail import GmailConnector
from .outlook import OutlookCalendarConnector, OutlookMailConnector

REGISTRY: dict[str, type[OAuthConnector]] = {
    "gmail": GmailConnector,
    "gcal": GCalConnector,
    "outlook": OutlookMailConnector,
    "outlook_cal": OutlookCalendarConnector,
}
MAIL_PROVIDERS = ("gmail", "outlook")


def get_connector(db, integration: Integration) -> OAuthConnector | None:
    cls = REGISTRY.get(integration.provider)
    if cls is None or not integration.enc_tokens:
        return None  # demo / paste-only integrations have no remote API
    return cls(db, integration)


__all__ = ["get_connector", "ConnectorError", "REGISTRY", "MAIL_PROVIDERS"]
