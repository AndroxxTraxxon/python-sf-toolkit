from abc import ABCMeta
from enum import Enum
from functools import cached_property
from types import TracebackType
from typing import Any, ClassVar, Iterable, Protocol, TypeVar

from httpx import (
    URL,
    AsyncBaseTransport,
    AsyncClient,
    BaseTransport,
    Client,
    Cookies,
    Request,
    Response,
)
from typing_extensions import override

from ._retry import AsyncRetryTransport, RetryTransport
from .apimodels import ApiVersion, OrgLimits, UserInfo
from .auth import (
    SalesforceAuth,
    SalesforceIdentityError,
    SalesforceLogin,
    SalesforceToken,
    TokenRefreshCallback,
)
from .auth._httpx import SESSION_REVISION_EXTENSION
from .exceptions import raise_for_status
from .logger import getLogger
from .metrics import ApiUsage, parse_api_usage
from .request_policy import request_policy

LOGGER = getLogger("client")

_T = TypeVar("_T")
_SCB = TypeVar("_SCB", bound="SalesforceClientBase")


def _transport_options(kwargs: dict[str, Any]) -> dict[str, Any]:
    # Keep these in kwargs too: HTTPX also uses them for proxy mounts, HTTP/2
    # dependency validation and client-level trust_env behavior.
    return {
        key: kwargs[key]
        for key in ("verify", "cert", "limits", "trust_env", "http1", "http2")
        if key in kwargs
    }


class OrgType(Enum):
    PRODUCTION = "Production"
    SCRATCH = "Scratch"
    SANDBOX = "Sandbox"
    DEVELOPER = "Developer"


class ClientBaseProto(Protocol):
    _base_url: URL
    cookies: Cookies

    def _enforce_trailing_slash(self, url: URL) -> URL: ...

    def build_request(self, method: str, url: str) -> Request: ...


class SalesforceClientBase(ClientBaseProto, metaclass=ABCMeta):
    token_refresh_callback: TokenRefreshCallback | None = None
    api_version: ApiVersion | None = None
    _versions: dict[float, ApiVersion] | None = None
    _userinfo: UserInfo | None = None
    api_usage: ApiUsage | None = None
    connection_name: str

    DEFAULT_CONNECTION_NAME: ClassVar[str] = "default"

    def register(
        self: _SCB,
        api_version: ApiVersion | int | float | str | None = None,
        connection_name: str = DEFAULT_CONNECTION_NAME,
    ):
        if api_version is not None:
            self.api_version = ApiVersion.lazy_build(api_version)
        self.connection_name = connection_name
        type(self).register_connection(connection_name, self)

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        cls._connections: dict[str, "SalesforceClientBase"] = {}

    def handle_token_refresh(self, token: SalesforceToken):
        # Legacy callers also go through the authoritative session transition.
        if isinstance(self.auth, SalesforceAuth):
            self.auth.install_session(token)
        else:
            self._derive_base_url(token)
            self._notify_token_refresh(token)

    def _notify_token_refresh(self, token: SalesforceToken):
        if self.token_refresh_callback:
            self.token_refresh_callback(token)

    @staticmethod
    def _userinfo_identity(info: UserInfo):
        values = (info.organization_id, info.user_id)
        if any(
            not isinstance(value, str)
            or len(value) not in {15, 18}
            or not value.isascii()
            or not value.isalnum()
            for value in values
        ):
            raise ValueError("Invalid Salesforce userinfo identity")
        return tuple(value[:15] for value in values)

    def _install_session_routing(self, token, userinfo):
        # Called only under the auth's state lock. No network or user callbacks.
        if userinfo is not None and self._userinfo is not None:
            if self._userinfo_identity(userinfo) != self._userinfo_identity(
                self._userinfo
            ):
                raise SalesforceIdentityError(
                    "Refusing session renewal: authenticated org or user changed"
                )
        base = self._enforce_trailing_slash(
            token.instance if token is not None else URL("")
        )
        self._base_url = base
        if userinfo is not None:
            self._userinfo = userinfo

    @classmethod
    def _parse_userinfo(cls, response: Response) -> UserInfo:
        try:
            info = UserInfo(**response.json())
            cls._userinfo_identity(info)
        except (TypeError, ValueError):
            raise ValueError("Invalid Salesforce userinfo response") from None
        return info

    def _record_userinfo(self, response: Response):
        info = self._parse_userinfo(response)
        auth = self.auth
        with auth._session_lock:
            snapshot = auth.session_snapshot()
            token = snapshot.token
            if (
                token is not None
                and response.request.headers.get("Authorization")
                == f"Bearer {token.token}"
                and response.request.extensions.get(SESSION_REVISION_EXTENSION)
                == snapshot.revision
            ):
                self._userinfo = info
            elif self._userinfo is None:
                raise RuntimeError(
                    "Session changed during userinfo initialization; create a fresh client"
                )

    def set_token_refresh_callback(self, callback: TokenRefreshCallback):
        self.token_refresh_callback = callback

    def _derive_base_url(self, session: SalesforceToken):
        self._base_url = self._enforce_trailing_slash(session.instance)

    def _set_replay_cookies(self, request: Request) -> None:
        self.cookies.set_cookie_header(request)

    def _session_refresh_request(self):
        auth = self.auth
        if not isinstance(auth, SalesforceAuth) or auth.login is None:
            raise ValueError(
                "Session refresh requires a login method; create a client with fresh credentials instead"
            )
        previous = auth.session_snapshot()
        renewal = SalesforceAuth(
            login=auth.login, cookie_callback=self._set_replay_cookies
        )
        # A relative, bare read follows the newly authenticated instance rather
        # than an old base URL. Do not copy stale user headers/cookies into it.
        request = Request(
            "GET", "/services/oauth2/userinfo", headers={"Accept": "application/json"}
        )
        return auth, previous, renewal, request

    def _session_refreshed(self, auth, previous, renewal, response) -> None:
        if self.auth is not auth:
            raise RuntimeError("Client authentication changed during session refresh")
        if renewal.token is None:
            raise RuntimeError("Session refresh did not produce an authenticated token")
        # An in-flight refresh must not overwrite a newer session installed by
        # another request. The temporary auth never changes this client's base.
        info = self._parse_userinfo(response)
        auth.install_session(renewal.token, expected=previous, userinfo=info)

    @property
    def org_type(self) -> OrgType:
        if not self._base_url:
            raise ValueError("Base URL is not set on the client.")
        if ".scratch." in self._base_url.host.lower():
            return OrgType.SCRATCH
        elif ".sandbox." in self._base_url.host.lower():
            return OrgType.SANDBOX
        elif self._base_url.host.lower().split(".", 1)[0].endswith("-dev-ed"):
            return OrgType.DEVELOPER
        else:
            return OrgType.PRODUCTION

    @property
    def data_url(self):
        if not self.api_version:
            assert hasattr(self, "_versions") and self._versions, ""
            self.api_version = self._versions[max(self._versions)]
        return self.api_version.url

    def _userinfo_request(self):
        return self.build_request("GET", "/services/oauth2/userinfo")

    def _versions_request(self):
        return self.build_request("GET", "/services/data")

    @property
    def sobjects_url(self):
        return f"{self.data_url}/sobjects"

    def composite_sobjects_url(self, sobject: str | None = None):
        url = f"{self.data_url}/composite/sobjects"
        if sobject:
            url += "/" + sobject
        return url

    @property
    def tooling_url(self):
        return f"{self.data_url}/tooling"

    @property
    def tooling_sobjects_url(self):
        return f"{self.tooling_url}/sobjects"

    @property
    def metadata_url(self):
        return f"{self.data_url}/metadata"

    @classmethod
    def get_connection(cls: type[_SCB], name: str | None = None) -> _SCB:
        return cls._connections[name or cls.DEFAULT_CONNECTION_NAME]  # pyright: ignore[reportReturnType]

    @classmethod
    def register_connection(cls: type[_SCB], connection_name: str, instance: _SCB):
        if connection_name in cls._connections:
            raise KeyError(
                f"SalesforceClient connection '{connection_name}' has already been registered."
            )
        cls._connections[connection_name] = instance

    @classmethod
    def unregister_connection(cls: type[_SCB], name_or_instance: str | _SCB):
        if isinstance(name_or_instance, str):
            names_to_unregister = [name_or_instance]
        else:
            names_to_unregister = [
                name
                for name, instance in cls._connections.items()
                if instance is name_or_instance
            ]
        for name in names_to_unregister:
            if name in cls._connections:
                del cls._connections[name]


class AsyncSalesforceClient(AsyncClient, SalesforceClientBase):
    _auth: SalesforceAuth
    token_refresh_callback: TokenRefreshCallback | None

    def __init__(
        self,
        login: SalesforceLogin | None = None,
        token: SalesforceToken | None = None,
        token_refresh_callback: TokenRefreshCallback | None = None,
        api_version: ApiVersion | int | float | str | None = None,
        connection_name: str = SalesforceClientBase.DEFAULT_CONNECTION_NAME,
        max_retries: int = 3,
        backoff_factor: float = 0.5,
        transport: AsyncBaseTransport | None = None,
        allowed_resource_origins: Iterable[str | URL] = (),
        **kwargs: Any,
    ):
        assert login or token, (
            "Either auth or session parameters are required.\n"
            "Both are permitted simultaneously."
        )
        if transport is None:
            transport = AsyncRetryTransport(
                max_retries=max_retries,
                backoff_factor=backoff_factor,
                **_transport_options(kwargs),
            )
        kwargs.setdefault("timeout", 60)
        kwargs.setdefault("headers", {"Accept": "application/json"})
        super().__init__(
            auth=SalesforceAuth(
                login,
                token,
                self._notify_token_refresh,
                allowed_resource_origins,
                cookie_callback=self._set_replay_cookies,
                session_callback=self._install_session_routing,
            ),
            transport=transport,
            **kwargs,
        )
        if token:
            self._derive_base_url(token)
        self.token_refresh_callback = token_refresh_callback
        # Publish to the connection registry only after routing/callback state
        # is initialized, so another thread cannot observe a partial client.
        self.register(api_version, connection_name)

    @override
    async def __aenter__(self):
        _ = await super().__aenter__()
        try:
            self._record_userinfo(await self.send(self._userinfo_request()))
            if self.api_version:
                self.api_version = (await self.versions())[self.api_version.version]
            else:
                self.api_version = (await self.versions())[max(await self.versions())]
            LOGGER.info(
                "Logged into %s as %s (%s)",
                self.base_url,
                self._userinfo.name,
                self._userinfo.preferred_username,
            )
        except Exception as e:
            await self.__aexit__(type(e), e, e.__traceback__)
            raise
        return self

    @override
    async def aclose(self):
        self.unregister_connection(self.connection_name)
        self.unregister_connection(self)
        return await super().aclose()

    @override
    async def __aexit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_value: BaseException | None = None,
        traceback: TracebackType | None = None,
    ) -> None:
        self.unregister_connection(self.connection_name)
        self.unregister_connection(self)
        return await super().__aexit__(exc_type, exc_value, traceback)

    @override
    async def send(self, request: Request, **kwargs: Any) -> Response:
        if not request_policy(request).allow_redirects:
            kwargs["follow_redirects"] = False
        return await super().send(request, **kwargs)

    @override
    async def request(
        self,
        method: str,
        url: URL | str,
        resource_name: str = "",
        response_status_raise: bool = True,
        **kwargs: Any,
    ) -> Response:
        response = await super().request(method, url, **kwargs)

        if response_status_raise:
            raise_for_status(response, resource_name)

        if sforce_limit_info := response.headers.get("Sforce-Limit-Info"):
            self.api_usage = parse_api_usage(sforce_limit_info)
        return response

    async def versions(self) -> dict[float, ApiVersion]:
        """
        Returns a dictionary of API versions available in the org asynchronously.
        https://developer.salesforce.com/docs/atlas.en-us.api_rest.meta/api_rest/dome_versions.htm

        Returns:
            dict[float, ApiVersion]: Dictionary of available API versions
        """
        response = await self.request("GET", "/services/data")
        versions_data = response.json()
        return {
            float(version["version"]): ApiVersion(
                float(version["version"]), version["label"], version["url"]
            )
            for version in versions_data
        }

    async def refresh_session(self) -> None:
        """Authenticate afresh and verify the session with a read-only call.

        This never resubmits a failed operation. After success, callers may
        deliberately retry reads or reconcile writes. A login method is required.
        """
        auth, previous, renewal, request = self._session_refresh_request()
        response = await self.send(request, auth=renewal, follow_redirects=False)
        raise_for_status(response, "session refresh")
        self._session_refreshed(auth, previous, renewal, response)

    @cached_property
    def metadata(self):
        """Async Metadata SOAP read/update resource (REST deploy is sync-only)."""
        from .resources.metadata_soap import AsyncMetadataSoapResource

        return AsyncMetadataSoapResource(self)


class SalesforceClient(Client, SalesforceClientBase):
    token_refresh_callback: TokenRefreshCallback | None
    connection_name: str
    _auth: SalesforceAuth

    def __init__(
        self,
        connection_name: str = SalesforceClientBase.DEFAULT_CONNECTION_NAME,
        login: SalesforceLogin | None = None,
        token: SalesforceToken | None = None,
        token_refresh_callback: TokenRefreshCallback | None = None,
        api_version: ApiVersion | int | float | str | None = None,
        max_retries: int = 3,
        backoff_factor: float = 0.5,
        transport: BaseTransport | None = None,
        allowed_resource_origins: Iterable[str | URL] = (),
        **kwargs: Any,
    ):
        assert login or token, (
            "Either auth or session parameters are required.\n"
            "Both are permitted simultaneously."
        )
        auth = SalesforceAuth(
            login,
            token,
            self._notify_token_refresh,
            allowed_resource_origins,
            cookie_callback=self._set_replay_cookies,
            session_callback=self._install_session_routing,
        )
        if "timeout" not in kwargs:
            kwargs["timeout"] = 60  # apply generous default timeout
        if transport is None:
            transport = RetryTransport(
                max_retries=max_retries,
                backoff_factor=backoff_factor,
                **_transport_options(kwargs),
            )
        super().__init__(auth=auth, transport=transport, **kwargs)
        if token:
            self._derive_base_url(token)
        self.token_refresh_callback = token_refresh_callback
        self.connection_name = connection_name
        self.register(connection_name=connection_name, api_version=api_version)

    @override
    def __str__(self):
        if not (isinstance(self.auth, SalesforceAuth) and self.auth.token is not None):
            return f"{type(self).__name__} ({self.connection_name})"
        return (
            f"{type(self).__name__} ({self.connection_name}) -> "
            f"{self.auth.token.instance.host} as {(_ui := self._userinfo) and _ui.preferred_username}"
        )

    def handle_async_clone_token_refresh(self, token: SalesforceToken):
        self._auth.token = token

    @override
    def __enter__(self):
        _ = Client.__enter__(self)
        try:
            self._record_userinfo(self.send(self._userinfo_request()))
            if _av := getattr(self, "api_version", None):
                self.api_version = self.versions[_av.version]
            else:
                self.api_version = self.versions[max(self.versions)]
            LOGGER.info(
                "Logged into %s as %s (%s)",
                self.base_url,
                self._userinfo.name,
                self._userinfo.preferred_username,
            )
        except Exception as e:
            self.__exit__(type(e), e, e.__traceback__)
            raise
        return self

    @override
    def __exit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_value: BaseException | None = None,
        traceback: TracebackType | None = None,
    ):
        self.unregister_connection(self.connection_name)
        self.unregister_connection(self)
        return super().__exit__(exc_type, exc_value, traceback)

    @override
    def close(self):
        self.unregister_connection(self.connection_name)
        self.unregister_connection(self)
        return super().close()

    @override
    def send(self, request: Request, **kwargs: Any) -> Response:
        if not request_policy(request).allow_redirects:
            kwargs["follow_redirects"] = False
        return super().send(request, **kwargs)

    @override
    def request(
        self,
        method: str,
        url: URL | str,
        resource_name: str = "",
        response_status_raise: bool = True,
        **kwargs: Any,
    ) -> Response:
        response = super().request(method, url, **kwargs)

        if response_status_raise:
            raise_for_status(response, resource_name)

        sforce_limit_info: str | None = response.headers.get("Sforce-Limit-Info")
        if sforce_limit_info:
            self.api_usage = parse_api_usage(sforce_limit_info)
        return response

    @cached_property
    def versions(self) -> dict[float, ApiVersion]:
        """
        Returns a dictionary of API versions available in the org.

        Returns:
            list[ApiVersion]: List of available API versions
        """
        response = self.request("GET", "/services/data")
        versions_data = response.json()
        return {
            (f_ver := float(version["version"])): ApiVersion(
                f_ver, version["label"], version["url"]
            )
            for version in versions_data
        }

    def limits(self):
        """
        Returns a dictionary of API versions available in the org.

        Returns:
            OrgLimits: dict-like object of available limits
        """
        return OrgLimits(**self.get(self.data_url + "/limits/").json())

    def refresh_session(self) -> None:
        """Authenticate afresh and verify the session without replaying a write.

        Requires a login method; token-only clients need fresh credentials.
        The previous session remains installed if renewal/verification fails.
        """
        auth, previous, renewal, request = self._session_refresh_request()
        response = self.send(request, auth=renewal, follow_redirects=False)
        raise_for_status(response, "session refresh")
        self._session_refreshed(auth, previous, renewal, response)

    # resources for the client
    @property
    def tooling(self) -> "ToolingResource":
        try:
            return self._tooling
        except AttributeError:
            if "Tooling" not in globals():
                global ToolingResource
                from .resources.tooling import ToolingResource
            self._tooling = ToolingResource(self)
            return self._tooling

    @property
    def metadata(self) -> "MetadataResource":
        try:
            return self._metadata
        except AttributeError:
            if "MetadataResource" not in globals():
                global MetadataResource
                from .resources.metadata import MetadataResource
            self._metadata = MetadataResource(self)
            return self._metadata

    @tooling.deleter
    def tooling(self):
        try:
            del self._tooling
        except AttributeError:
            pass
