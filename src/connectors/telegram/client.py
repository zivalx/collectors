"""Low-level Telegram API client using Telethon."""

from telethon import TelegramClient as TelethonClient
from telethon.errors import SessionPasswordNeededError
from datetime import datetime, timezone
from typing import List, Optional
import logging

from connectors.telegram.models import TelegramClientConfig
from connectors.common.exceptions import (
    AuthenticationError,
    AuthFailed,
    Blocked,
    ConnectorError,
    DataFetchError,
    NotFound,
    RateLimited,
    SourceDown,
    SourceError,
)
from connectors.common.classify import error_for_exception
from connectors.common.redact import redact

logger = logging.getLogger(__name__)

# Telethon exception class names, the class's own or a base class's (the RPC
# families); matched by name so the mapping needs no SDK.
_ERRORS = {
    "FloodWaitError": RateLimited,
    "ChannelPrivateError": Blocked,
    "UsernameNotOccupiedError": NotFound,
    "UsernameInvalidError": NotFound,
    "AuthKeyUnregisteredError": AuthFailed,
    # FloodPremiumWaitError, SlowModeWaitError...; like FloodWaitError, all carry .seconds.
    "FloodError": RateLimited,
    "UnauthorizedError": AuthFailed,
    "ForbiddenError": Blocked,
    "ServerError": SourceDown,
    "TimedOutError": SourceDown,
}
# get_entity raises a ValueError with these, from UsernameNotOccupiedError or alone.
_NOT_FOUND_TEXT = ("No user has", "Cannot find any entity")


def _error_class(exc: BaseException) -> type[SourceError] | None:
    for cls in type(exc).__mro__:
        if cls.__name__ in _ERRORS:
            return _ERRORS[cls.__name__]
    return None


def _classify(exc: BaseException) -> ConnectorError:
    """The shared error a Telethon exception stands for, its message redacted."""
    message = redact(exc)
    error_class = _error_class(exc)
    if error_class is None and isinstance(exc, ValueError):
        cause = exc.__cause__
        if (cause is not None and _error_class(cause) is NotFound) or any(
            text in message for text in _NOT_FOUND_TEXT
        ):
            error_class = NotFound
    if error_class is None:
        # Timeouts and connection errors are SourceDown.
        return error_for_exception(exc, source="telegram") or DataFetchError(message)
    return error_class(
        message,
        source="telegram",
        retry_after=getattr(exc, "seconds", None) if error_class is RateLimited else None,
    )


class TelegramClient:
    """Low-level Telegram API client using Telethon.

    Handles connection lifecycle, non-interactive auth via callbacks,
    and raw API calls.

    Extracted from trender/app/services/telegram_collector.py lines 14-83.
    """

    def __init__(self, config: TelegramClientConfig):
        """Initialize Telegram client.

        Args:
            config: Telegram client configuration with credentials
        """
        self.config = config
        self._client = TelethonClient(
            config.session_name,
            int(config.api_id),  # Telethon needs an int; env vars arrive as str
            config.api_hash,
        )

    async def __aenter__(self):
        """Async context manager entry - connect and authenticate.

        Replaces interactive input() calls with async callbacks.
        """
        await self._client.connect()

        if not await self._client.is_user_authorized():
            if not self.config.phone:
                raise AuthenticationError("Phone number required for authentication")

            try:
                # Send code request
                await self._client.send_code_request(self.config.phone)

                # Get code from callback (replaces input() at line 28)
                if self.config.auth_code_callback:
                    code = await self.config.auth_code_callback()
                    await self._client.sign_in(self.config.phone, code)
                else:
                    raise AuthenticationError(
                        "auth_code_callback required for authentication"
                    )

                if await self._client.is_user_authorized():
                    logger.info("Telegram client authorized successfully")

            except SessionPasswordNeededError:
                # 2FA enabled - get password from callback (replaces input() at line 33)
                if self.config.auth_password_callback:
                    password = await self.config.auth_password_callback()
                    await self._client.sign_in(password=password)
                    logger.info("Telegram 2FA authentication successful")
                else:
                    raise AuthenticationError(
                        "auth_password_callback required for 2FA authentication"
                    )

        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit - disconnect client."""
        await self._client.disconnect()
        logger.info("Telegram client disconnected")

    async def fetch_messages(
        self,
        channel: str,
        limit: int = 200,
        include_replies: bool = True,
        since: Optional[datetime] = None,
    ) -> List:
        """Fetch messages from a channel with optional replies.

        Extracted from trender/app/services/telegram_collector.py lines 54-83.

        Args:
            channel: Channel username or ID
            limit: Maximum messages to fetch
            include_replies: Whether to fetch replies for each message
            since: If given, only messages dated at or after this time (naive
                values are taken as UTC). Messages are read newest first and
                reading stops at the first older one; ``limit`` stays an upper bound.

        Returns:
            List of Telethon Message objects with replies attached

        Raises:
            RateLimited, Blocked, NotFound, AuthFailed, DataFetchError: If fetching fails
        """
        try:
            # Get channel entity
            channel_entity = await self._client.get_entity(channel)

            # Fetch messages
            if since is None:
                messages = await self._client.get_messages(channel_entity, limit=limit)
            else:
                if since.tzinfo is None:
                    since = since.replace(tzinfo=timezone.utc)
                messages = []
                async for message in self._client.iter_messages(
                    channel_entity, limit=limit
                ):
                    sent = message.date
                    if sent is not None and sent.tzinfo is None:
                        sent = sent.replace(tzinfo=timezone.utc)
                    if sent is not None and sent < since:
                        break
                    messages.append(message)

            # Fetch replies if requested (lines 62-78)
            if include_replies:
                for message in messages:
                    if message.replies and message.replies.replies > 0:
                        try:
                            replies = []
                            async for reply in self._client.iter_messages(
                                channel_entity, reply_to=message.id
                            ):
                                replies.append(reply)
                            message.replies = replies
                        except Exception as e:
                            logger.error(
                                f"Error fetching replies for message {message.id}: {e}"
                            )
                            message.replies = []

            logger.info(f"Fetched {len(messages)} messages from channel: {channel}")
            return messages

        except Exception as e:
            error = _classify(e)
            error.args = (
                redact(
                    f"Error fetching from channel {channel}: {error}",
                    [self.config.api_hash],
                ),
            )
            raise error from None
