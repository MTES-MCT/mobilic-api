import hmac
from calendar import timegm
from datetime import datetime, timezone
from functools import wraps

import graphene
from flask import g, after_this_request, request
from flask_jwt_extended import (
    create_access_token,
    create_refresh_token,
    verify_jwt_in_request,
    current_user as current_actor,
    get_jwt_identity,
    JWTManager,
)
from flask_jwt_extended.exceptions import (
    JWTExtendedException,
    NoAuthorizationError,
    InvalidHeaderError,
    UserLookupError,
)
from flask_jwt_extended.view_decorators import (
    _decode_jwt_from_headers,
    jwt_required,
)
from jwt import PyJWTError
from werkzeug.local import LocalProxy

CLIENT_ID_HTTP_HEADER_NAME = "X-CLIENT-ID"
EMPLOYMENT_TOKEN_HTTP_HEADER_NAME = "X-EMPLOYMENT-TOKEN"


def current_flask_user():
    try:
        verify_jwt_in_request()
    except:
        return None
    return current_actor


current_user = LocalProxy(lambda: g.get("user") or current_flask_user())

from app.models.controller_user import ControllerUser
from app.models.user import User
from app import app, db
from app.helpers.errors import AuthenticationError, AuthorizationError

jwt = JWTManager(app)


def verify_oauth_token_in_request():
    from app.helpers.oauth import OAuth2Token

    # We use the internal function from flask-jwt-extended to extract the token part in the authorization header
    # rather than reimplementing our own
    oauth_token_string, _ = _decode_jwt_from_headers()
    matching_token = OAuth2Token.query.filter(
        OAuth2Token.token == oauth_token_string
    ).one_or_none()

    if not matching_token or matching_token.is_revoked:
        app.logger.info(f"Invalid oauth token")
        raise AuthenticationError("Invalid token")

    from app.helpers.oauth.models import OAuth2Client
    from app.helpers.errors import ClientSuspendedError

    client = OAuth2Client.query.filter_by(id=matching_token.client_id).first()
    if client and client.is_suspended:
        raise ClientSuspendedError(f"Client {client.name} is suspended")

    g.user = matching_token.user
    g.client_id = matching_token.client_id


def check_employment_token():
    from app.helpers.oauth.models import ThirdPartyClientEmployment
    from app.helpers.api_key_authentication import (
        check_protected_client_id_company_id,
    )

    client_id = request.headers.get(CLIENT_ID_HTTP_HEADER_NAME)
    token = request.headers.get(EMPLOYMENT_TOKEN_HTTP_HEADER_NAME)
    if not client_id or not token:
        return

    if not client_id.isnumeric():
        app.logger.info(f"Invalid {CLIENT_ID_HTTP_HEADER_NAME}")
        raise AuthenticationError("Invalid token")

    matching_token = ThirdPartyClientEmployment.query.filter(
        ThirdPartyClientEmployment.client_id == client_id,
        ThirdPartyClientEmployment.access_token == token,
        ~ThirdPartyClientEmployment.is_dismissed,
    ).one_or_none()
    if not matching_token:
        app.logger.info(f"Invalid {EMPLOYMENT_TOKEN_HTTP_HEADER_NAME}")
        raise AuthenticationError("Invalid token")

    if not check_protected_client_id_company_id(
        matching_token.employment.company_id
    ):
        raise AuthenticationError("Company token has been revoked")

    g.user = matching_token.employment.user
    g.client_id = matching_token.client_id
    g.company = matching_token.employment.company


def check_impersonate_user():
    from app.models import UserReadToken

    impersonation_token = request.headers.get("Impersonation-Token")
    if impersonation_token:
        existing_token = UserReadToken.get_token(impersonation_token)
        g.user = existing_token.user
        g.user_data_max_date = existing_token.creation_day
        g.user_data_min_date = existing_token.history_start_day
        g.read_only_access = True


def is_third_party_request():
    return bool(g.get("client_id"))


def check_auth():
    if current_user:
        return
    check_employment_token()
    check_impersonate_user()
    if g.get("user"):
        return
    try:
        verify_jwt_in_request()
    except (NoAuthorizationError, InvalidHeaderError) as e:
        app.logger.info(f"Authorization error: {str(e)}")
        raise AuthenticationError(
            "Unable to find a valid cookie or authorization header"
        )
    except UserLookupError as e:
        app.logger.info(f"User lookup error: {str(e)}")
        raise AuthenticationError("Invalid token")
    except (JWTExtendedException, PyJWTError):
        verify_oauth_token_in_request()


def _auth_decorator(required=True):
    def decorator(f=lambda *args, **kwargs: None):
        @wraps(f)
        def wrapper(*args, **kwargs):
            try:
                check_auth()
            except:
                if required:
                    raise
            return f(*args, **kwargs)

        return wrapper

    return decorator


require_auth = _auth_decorator(required=True)
optional_auth = _auth_decorator(required=False)


def wrap_jwt_errors(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        try:
            return f(*args, **kwargs)
        except (NoAuthorizationError, InvalidHeaderError) as e:
            app.logger.info(f"Authorization error: {str(e)}")
            raise AuthenticationError(
                "Unable to find a valid cookie or authorization header"
            )
        except (JWTExtendedException, PyJWTError) as e:
            app.logger.info(f"JWT error: {str(e)}")
            raise AuthenticationError("Invalid token")

    return wrapper


@jwt.expired_token_loader
def raise_expired_token_error(jwt_header, jwt_payload):
    raise AuthenticationError(f"Expired {jwt_payload['type']} token")


@jwt.user_lookup_loader
def get_user_from_token_identity(jwt_header, jwt_payload):
    if jwt_payload["identity"].get("totp_required"):
        return None
    if jwt_payload["identity"].get("controller"):
        controller_user = ControllerUser.query.get(
            jwt_payload["identity"]["controllerUserId"]
        )
        return controller_user
    identity = jwt_payload["identity"]
    user = User.query.get(identity["id"])
    if not user:
        return None
    # Check that token is not revoked
    token_issued_at = jwt_payload["iat"]
    if user.latest_token_revocation_time and token_issued_at < int(
        user.latest_token_revocation_time.timestamp()
    ):
        return None
    g.client_id = identity.get("client_id")

    # Impersonation: JWT subject is the admin, target is in impersonate_as
    impersonate_as = identity.get("impersonate_as")
    if impersonate_as:
        target = User.query.get(impersonate_as)
        if not target:
            return None
        g.impersonate_by = user.id
        g.impersonated_user_id = target.id
        return target

    return user


def create_access_tokens_for(
    user,
    client_id=None,
    refresh_token_string=None,
):
    from app.models.refresh_token import RefreshToken

    if refresh_token_string is None:
        refresh_token_string = RefreshToken.create_refresh_token(user)

    tokens = {
        "access_token": create_access_token(
            {
                "id": user.id,
                "client_id": client_id,
            },
            expires_delta=app.config["ACCESS_TOKEN_EXPIRATION"],
        ),
        "refresh_token": create_refresh_token(
            {
                "id": user.id,
                "token": refresh_token_string,
                "client_id": client_id,
            },
            expires_delta=app.config["REFRESH_TOKEN_EXPIRATION"],
        ),
    }
    db.session.commit()
    return tokens


def set_auth_cookies_helper(
    response,
    access_token=None,
    refresh_token=None,
    user_id=None,
    controller_user_id=None,
    fc_token=None,
    ac_token=None,
):
    """
    Set authentication cookies on response.

    Args:
        response: Flask response object
        access_token: JWT access token
        refresh_token: JWT refresh token
        user_id: User ID (for regular users)
        controller_user_id: Controller user ID (for controller users)
        fc_token: FranceConnect token
        ac_token: AgentConnect token
    """
    # Cookie expiration times
    now = datetime.now(timezone.utc)
    access_token_expires = now + app.config["ACCESS_TOKEN_EXPIRATION"]
    session_expires = now + app.config["REFRESH_TOKEN_EXPIRATION"]

    # Cookies common parameters
    common_cookie_params = {
        "secure": app.config["JWT_COOKIE_SECURE"],
        "expires": session_expires,
    }

    # Cookies helper
    def set_cookie_with_defaults(name, value, **extra_params):
        params = common_cookie_params.copy()
        params.update(extra_params)
        response.set_cookie(name, value=value, **params)

    # Cookies auth (access and refresh tokens)
    set_cookie_with_defaults(
        app.config["JWT_ACCESS_COOKIE_NAME"],
        access_token,
        expires=access_token_expires,
        httponly=True,
        path=app.config["JWT_ACCESS_COOKIE_PATH"],
        samesite="Strict",
    )

    set_cookie_with_defaults(
        app.config["JWT_REFRESH_COOKIE_NAME"],
        refresh_token,
        httponly=True,
        path=app.config["JWT_REFRESH_COOKIE_PATH"],
        samesite="Strict",
    )

    # Token expiration time cookie
    set_cookie_with_defaults(
        "atEat",
        str(timegm(access_token_expires.utctimetuple())),
        httponly=False,
    )

    # User identification cookies
    if user_id is not None:
        set_cookie_with_defaults("userId", str(user_id), httponly=False)

    if controller_user_id is not None:
        set_cookie_with_defaults(
            "controllerId", str(controller_user_id), httponly=False
        )

    # FranceConnect cookies
    if fc_token:
        set_cookie_with_defaults(
            "fct",
            fc_token,
            httponly=True,
            path="/api/fc/logout",
            samesite="Strict",
        )
        set_cookie_with_defaults("hasFc", "true", httponly=False)

    # AgentConnect cookies
    if ac_token:
        set_cookie_with_defaults(
            "act",
            ac_token,
            httponly=True,
            path="/api/ac/logout",
            samesite="Strict",
        )
        set_cookie_with_defaults("hasAc", "true", httponly=False)


def set_auth_cookies(
    response,
    access_token=None,
    refresh_token=None,
    user_id=None,
    fc_token=None,
    ac_token=None,
):
    """Set authentication cookies for regular users."""
    return set_auth_cookies_helper(
        response=response,
        access_token=access_token,
        refresh_token=refresh_token,
        user_id=user_id,
        fc_token=fc_token,
        ac_token=ac_token,
    )


def unset_auth_cookies(response):
    response.delete_cookie(
        app.config["JWT_ACCESS_COOKIE_NAME"],
        path=app.config["JWT_ACCESS_COOKIE_PATH"],
    )
    response.delete_cookie(
        app.config["JWT_REFRESH_COOKIE_NAME"],
        path=app.config["JWT_REFRESH_COOKIE_PATH"],
    )
    response.delete_cookie("userId", path="/")
    response.delete_cookie("controllerId", path="/")
    response.delete_cookie("atEat", path="/")


def unset_fc_auth_cookies(response):
    response.delete_cookie("fct", path="/api/fc/logout")
    response.delete_cookie("hasFc", path="/")


def unset_ac_auth_cookies(response):
    response.delete_cookie("act", path="/api/ac/logout")
    response.delete_cookie("hasAc", path="/")


def bind_sso_state(response, cookie_name, state):
    response.set_cookie(
        cookie_name,
        state,
        max_age=600,
        httponly=True,
        secure=app.config["JWT_COOKIE_SECURE"],
        samesite="Strict",
        path="/",
    )


def verify_sso_state(cookie_name, state):
    expected = request.cookies.get(cookie_name)
    if not expected or not state or not hmac.compare_digest(expected, state):
        raise AuthenticationError("Invalid state parameter")


class UserTokens(graphene.ObjectType):
    access_token = graphene.String(description="Jeton d'accès")
    refresh_token = graphene.String(description="Jeton de rafraichissement")


class LoginOutput(graphene.ObjectType):
    access_token = graphene.String(description="Jeton d'accès")
    refresh_token = graphene.String(description="Jeton de rafraichissement")
    totp_required = graphene.Boolean(description="2FA TOTP requis")


def create_totp_challenge_token(user):
    from datetime import timedelta

    return create_access_token(
        {"id": user.id, "totp_required": True},
        expires_delta=timedelta(minutes=5),
    )


class UserTokensWithFC(UserTokens, graphene.ObjectType):
    fc_token = graphene.String(description="Jeton d'accès")


class UserTokensWithAC(UserTokens, graphene.ObjectType):
    ac_token = graphene.String(description="Jeton d'accès")


def require_auth_with_write_access(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if g.get("read_only_access", False):
            raise AuthorizationError(
                "Mutations are not allowed in read access mode"
            )
        return f(*args, **kwargs)

    return require_auth(wrapper)


class AuthenticatedMutation(graphene.Mutation, abstract=True):
    @classmethod
    def __init_subclass__(cls, **kwargs):
        cls.mutate = require_auth_with_write_access(cls.mutate)
        super(AuthenticatedMutation, cls).__init_subclass__(**kwargs)


class CheckOutput(graphene.ObjectType):
    success = graphene.Boolean()
    user_id = graphene.Int()


class CheckQuery(graphene.ObjectType):
    """
    Test de validité du jeton d'accès.

    """

    check_auth = graphene.Field(CheckOutput, required=True)

    @require_auth
    def resolve_check_auth(self, info):
        return CheckOutput(success=True, user_id=current_user.id)


def _issue_tokens_and_set_cookies(user, client_id, refresh_token_string):
    tokens = create_access_tokens_for(
        user,
        client_id=client_id,
        refresh_token_string=refresh_token_string,
    )

    @after_this_request
    def set_cookies(response):
        set_auth_cookies(response, user_id=user.id, **tokens)
        return response

    return tokens


def find_live_successor(token_model, consumed_token, owner_id, max_hops=5):
    current = consumed_token
    for _ in range(max_hops):
        if not current.replaced_by_token:
            return None
        successor = token_model.get_token(current.replaced_by_token, owner_id)
        if successor is None:
            return None
        if successor.consumed_at is None:
            return successor
        current = successor
    return None


def revoke_token_chain(token_model, consumed_token, owner_id, max_hops=50):
    revoked_count = 0
    current = consumed_token
    for _ in range(max_hops):
        next_token = (
            token_model.get_token(current.replaced_by_token, owner_id)
            if current.replaced_by_token
            else None
        )
        db.session.delete(current)
        revoked_count += 1
        if next_token is None:
            break
        current = next_token
    return revoked_count


def get_replayable_consumed_token(token_model, token_string, owner_id, actor):
    """Handle a refresh token that failed atomic consumption.

    Returns the live successor to reissue when the replay happens within
    the reuse grace period, raises otherwise.
    """
    consumed_token = token_model.get_token(token_string, owner_id)

    if consumed_token is None or consumed_token.consumed_at is None:
        app.logger.error(
            f"Invalid refresh token for {actor} {owner_id}. Token not found in database."
        )
        raise AuthenticationError("Refresh token is invalid")

    grace_period = app.config["REFRESH_TOKEN_REUSE_GRACE_PERIOD"]
    now = datetime.now(tz=timezone.utc).replace(tzinfo=None)
    if consumed_token.consumed_at >= now - grace_period:
        successor = find_live_successor(token_model, consumed_token, owner_id)
        if successor is not None:
            app.logger.info(
                f"Refresh token replayed within grace period for {actor} {owner_id}, reissuing current tokens"
            )
            return successor

    # Replay beyond the grace period : possible token theft (RFC 9700
    # section 4.14), revoke every token derived from the replayed one.
    revoked_count = revoke_token_chain(token_model, consumed_token, owner_id)
    db.session.commit()
    app.logger.error(
        f"Refresh token reuse detected for {actor} {owner_id}. Revoked {revoked_count} descendant tokens."
    )
    raise AuthenticationError("Refresh token is invalid")


@wrap_jwt_errors
@jwt_required(refresh=True)
def refresh_token():
    from app.models.refresh_token import RefreshToken

    try:
        identity = get_jwt_identity()
        user_id = identity.get("id")
        token_string = identity.get("token")
        client_id = g.get("client_id")

        consumed_token = RefreshToken.consume(token_string, user_id)

        if consumed_token is None:
            successor = get_replayable_consumed_token(
                RefreshToken, token_string, user_id, "user"
            )
            return _issue_tokens_and_set_cookies(
                current_actor, client_id, successor.token
            )

        if (
            consumed_token.creation_time
            < datetime.now(tz=timezone.utc).replace(tzinfo=None)
            - app.config["REFRESH_TOKEN_EXPIRATION"]
        ):
            app.logger.info(f"Expired refresh token for user {user_id}")
            raise AuthenticationError("Refresh token has expired")

        successor_token_string = RefreshToken.create_refresh_token(
            current_actor
        )
        consumed_token.replaced_by_token = successor_token_string

        return _issue_tokens_and_set_cookies(
            current_actor, client_id, successor_token_string
        )

    except Exception as e:
        db.session.rollback()
        app.logger.error(f"Token refresh error: {str(e)}")

        @after_this_request
        def clear_cookies(response):
            unset_auth_cookies(response)
            return response

        raise


@wrap_jwt_errors
def logout():
    try:
        delete_refresh_token()
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        app.logger.error(f"Logout error: {str(e)}")

        @after_this_request
        def clear_cookies(response):
            unset_auth_cookies(response)
            return response

        raise


@jwt_required(refresh=True)
def delete_refresh_token():
    from app.models.refresh_token import RefreshToken
    from app.helpers.authentication_controller import (
        delete_controller_refresh_token,
    )

    identity = get_jwt_identity()
    if identity.get("controller"):
        delete_controller_refresh_token()
    else:
        user_id = identity.get("id")
        matching_refresh_token = RefreshToken.get_token(
            token=identity.get("token"),
            user_id=user_id,
        )

        if matching_refresh_token:
            if matching_refresh_token.consumed_at is not None:
                live_successor = find_live_successor(
                    RefreshToken, matching_refresh_token, user_id
                )
                if live_successor is not None:
                    db.session.delete(live_successor)
                    app.logger.info(
                        f"Live successor {live_successor.token} deleted for user {user_id} at logout"
                    )
            db.session.delete(matching_refresh_token)
            app.logger.info(
                f"Matching refresh token {identity.get('token')} deleted for user {user_id}"
            )
        else:
            app.logger.info(
                f"No matching refresh token found for user {user_id} at logout"
            )

        app.logger.info(f"Completed token cleanup for user {user_id}")
