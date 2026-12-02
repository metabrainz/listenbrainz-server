import requests
from flask import current_app, url_for

from data.model.external_service import ExternalServiceType
from listenbrainz.domain.brainz_service import BaseBrainzService

MUSICBRAINZ_SCOPES = ["musicbrainz:tag", "musicbrainz:rating", "profile", "email"]
SYNAPSE_SCOPES = ["synapse:notifications:inbox"]


def get_musicbrainz_scopes() -> list[str]:
    """ The scopes to request, which include Synapse's only where Synapse is set up.

    MetaBrainz rejects a login that requests Synapse scopes with an OAuth client that is not allowed them,
    such as one registered for local development.
    """
    if current_app.config.get("SYNAPSE_RABBITMQ_VHOST"):
        return MUSICBRAINZ_SCOPES + SYNAPSE_SCOPES
    return MUSICBRAINZ_SCOPES


def get_musicbrainz_service_type() -> ExternalServiceType:
    """ The service type MusicBrainz tokens of this ListenBrainz deployment are stored under. """
    # these are not MB deployments but LB deployments
    from listenbrainz.webserver import deploy_env
    if deploy_env == "test":
        return ExternalServiceType.MUSICBRAINZ_TEST
    elif deploy_env == "beta":
        return ExternalServiceType.MUSICBRAINZ_BETA
    return ExternalServiceType.MUSICBRAINZ_PROD


class MusicBrainzService(BaseBrainzService):

    def __init__(self):
        super(MusicBrainzService, self).__init__(
            service=get_musicbrainz_service_type(),
            client_id=current_app.config["OAUTH_CLIENT_ID"],
            client_secret=current_app.config["OAUTH_CLIENT_SECRET"],
            redirect_uri=url_for("login.musicbrainz_post", _external=True),
            authorize_url=current_app.config["OAUTH_AUTHORIZE_URL"],
            token_url=current_app.config["OAUTH_TOKEN_URL"],
            scopes=get_musicbrainz_scopes()
        )

    def get_user_info(self, token: str):
        response = requests.post(
            current_app.config["OAUTH_INTROSPECTION_URL"],
            data={
                "client_id": current_app.config["OAUTH_CLIENT_ID"],
                "client_secret": current_app.config["OAUTH_CLIENT_SECRET"],
                "token": token,
                "token_type_hint": "access_token",
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=10,
        )
        response.raise_for_status()
        return response.json()

    def get_user_profile(self, token: str):
        response = requests.get(
            current_app.config["OAUTH_USERINFO_URL"],
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
        )
        response.raise_for_status()
        return response.json()
