"""The Telegram wire contract, tested against captured payload shapes.

Pinned to Bot API 10.2. These are the assertions that would fail first if a
future Bot API release changed something underneath the integration, which is
why they name the documented behaviour rather than the current code's.
"""

from __future__ import annotations

import pytest

from yuno.channels.base import ChannelRejected, ChannelUnavailable
from yuno.channels.telegram import protocol


def message_update(update_id: int = 1, **overrides: object) -> dict[str, object]:
    """A minimal but realistic `message` update."""
    message: dict[str, object] = {
        "message_id": 42,
        "date": 1_770_000_000,
        "chat": {"id": -100123, "type": "supergroup", "title": "Ops"},
        "from": {"id": 7, "is_bot": False, "first_name": "Ada", "username": "ada"},
        "text": "hello",
    }
    message.update(overrides)
    return {"update_id": update_id, "message": message}


class TestEscaping:
    def test_escapes_the_three_html_entities(self) -> None:
        assert protocol.escape_html("a < b & c > d") == "a &lt; b &amp; c &gt; d"

    def test_escapes_ampersand_first(self) -> None:
        # `&` last would re-escape the entities the other replacements created,
        # and the reader would see a literal "&amp;lt;".
        assert protocol.escape_html("<") == "&lt;"
        assert protocol.escape_html("&lt;") == "&amp;lt;"

    def test_markdown_v2_escapes_every_reserved_character(self) -> None:
        reserved = "_*[]()~`>#+-=|{}.!"
        escaped = protocol.escape_markdown_v2(f"a{reserved}b")

        assert escaped == "a" + "".join("\\" + char for char in reserved) + "b"
        assert escaped.count("\\") == len(reserved)


class TestSplitting:
    def test_short_text_is_one_segment(self) -> None:
        assert protocol.split_message("hello") == ["hello"]

    def test_empty_text_yields_nothing(self) -> None:
        # `sendMessage` rejects empty text, so a blank segment would be a
        # guaranteed failure rather than an empty message.
        assert protocol.split_message("   \n  ") == []

    def test_splits_at_the_documented_ceiling(self) -> None:
        body = "x" * (protocol.MAX_MESSAGE_CHARS + 10)
        segments = protocol.split_message(body)

        assert len(segments) == 2
        assert all(len(segment) <= protocol.MAX_MESSAGE_CHARS for segment in segments)
        assert "".join(segments) == body

    def test_prefers_a_paragraph_break(self) -> None:
        first = "a" * 40
        second = "b" * 40
        segments = protocol.split_message(f"{first}\n\n{second}", limit=60)

        assert segments == [first, second]

    def test_falls_back_to_a_space(self) -> None:
        segments = protocol.split_message("aaaa bbbb cccc dddd", limit=12)

        assert segments[0] == "aaaa bbbb"
        assert "".join(segment.replace(" ", "") for segment in segments) == "aaaabbbbccccdddd"

    def test_cuts_an_unbroken_run_rather_than_giving_up(self) -> None:
        segments = protocol.split_message("x" * 25, limit=10)

        assert [len(segment) for segment in segments] == [10, 10, 5]

    def test_rejects_a_nonsense_limit(self) -> None:
        with pytest.raises(ValueError, match="positive"):
            protocol.split_message("hello", limit=0)


class TestParseUpdate:
    def test_normalises_a_plain_message(self) -> None:
        parsed = protocol.parse_update(message_update())

        assert parsed is not None
        assert parsed.update_id == 1
        assert parsed.chat_id == "-100123"
        assert parsed.text == "hello"
        assert parsed.sender == "@ada"
        assert parsed.external_message_id == "42"
        assert parsed.edited is False

    def test_returns_none_for_an_update_it_does_not_act_on(self) -> None:
        # A reaction or a member change is the ordinary case for a bot in a
        # group, not an error.
        assert protocol.parse_update({"update_id": 5, "message_reaction": {"chat": {}}}) is None

    def test_refuses_an_update_without_an_integer_id(self) -> None:
        # Without an update id there is no deduplication key at all.
        with pytest.raises(ChannelRejected, match="update_id"):
            protocol.parse_update({"message": {"chat": {"id": 1}}})

    def test_refuses_a_boolean_update_id(self) -> None:
        # `bool` is an `int` in Python: `True` would silently become update 1.
        with pytest.raises(ChannelRejected, match="update_id"):
            protocol.parse_update({"update_id": True, "message": {"chat": {"id": 1}}})

    def test_refuses_a_message_with_no_chat(self) -> None:
        with pytest.raises(ChannelRejected, match="chat id"):
            protocol.parse_update({"update_id": 1, "message": {"message_id": 1}})

    def test_marks_an_edit(self) -> None:
        update = message_update()
        update["edited_message"] = update.pop("message")

        parsed = protocol.parse_update(update)

        assert parsed is not None
        assert parsed.edited is True
        assert parsed.kind == "edited_message"

    def test_reads_a_caption_as_the_text(self) -> None:
        # "Here is the file, please summarise it" arrives as a caption; treating
        # it as empty would turn a real request into an ignored update.
        parsed = protocol.parse_update(
            message_update(
                text=None,
                caption="summarise this",
                document={"file_id": "abc", "file_name": "q3.pdf", "file_size": 2048},
            )
        )

        assert parsed is not None
        assert parsed.text == "summarise this"
        assert [item.kind for item in parsed.attachments] == ["document"]
        assert parsed.attachments[0].file_name == "q3.pdf"

    def test_takes_the_largest_photo_size(self) -> None:
        parsed = protocol.parse_update(
            message_update(
                photo=[
                    {"file_id": "small", "file_size": 100},
                    {"file_id": "large", "file_size": 9000},
                ]
            )
        )

        assert parsed is not None
        assert parsed.attachments[0].size_bytes == 9000

    def test_falls_back_to_a_display_name(self) -> None:
        parsed = protocol.parse_update(
            message_update(**{"from": {"id": 7, "first_name": "Ada", "last_name": "Lovelace"}})
        )

        assert parsed is not None
        assert parsed.sender == "Ada Lovelace"

    def test_attributes_a_channel_post_to_its_chat(self) -> None:
        update = message_update()
        post = dict(update.pop("message"))  # type: ignore[arg-type]
        post.pop("from")
        update["channel_post"] = post

        parsed = protocol.parse_update(update)

        assert parsed is not None
        assert parsed.sender == "Ops"


class TestCommands:
    @pytest.mark.parametrize(
        ("text", "command", "arguments"),
        [
            ("/help", "help", ""),
            ("/run research explain queues", "run", "research explain queues"),
            ("/RUN x", "run", "x"),
            ("  /status  ", "status", ""),
            ("not a command", "", ""),
            ("/", "", ""),
        ],
    )
    def test_splits_a_command_from_its_arguments(
        self, text: str, command: str, arguments: str
    ) -> None:
        assert protocol.parse_command(text) == (command, arguments)

    def test_strips_the_bot_mention(self) -> None:
        # Telegram addresses one bot in a group as `/run@yuno_bot`; a user
        # expects that to behave exactly like `/run`.
        assert protocol.parse_command("/run@yuno_bot explain") == ("run", "explain")


class TestBuildSendMessage:
    def test_uses_the_modern_link_preview_option(self) -> None:
        body = protocol.build_send_message(chat_id="1", text="hi")

        assert body["link_preview_options"] == {"is_disabled": True}
        assert "disable_web_page_preview" not in body

    def test_uses_reply_parameters_not_the_deprecated_field(self) -> None:
        body = protocol.build_send_message(chat_id="1", text="hi", reply_to_external_id="42")

        assert body["reply_parameters"] == {
            "message_id": 42,
            "allow_sending_without_reply": True,
        }
        assert "reply_to_message_id" not in body

    def test_omits_reply_parameters_when_there_is_nothing_to_quote(self) -> None:
        assert "reply_parameters" not in protocol.build_send_message(chat_id="1", text="hi")


class TestResultParsing:
    def test_unwraps_a_successful_envelope(self) -> None:
        assert protocol.parse_result({"ok": True, "result": {"message_id": 9}}) == {"message_id": 9}

    def test_reads_retry_after_from_parameters(self) -> None:
        # Documented location: inside `parameters`, not at the top level and not
        # in a header.
        with pytest.raises(ChannelUnavailable) as raised:
            protocol.parse_result(
                {
                    "ok": False,
                    "error_code": 429,
                    "description": "Too Many Requests: retry after 12",
                    "parameters": {"retry_after": 12},
                },
                status_code=429,
            )

        assert raised.value.retry_after_seconds == 12.0
        assert raised.value.retryable is True

    def test_trusts_the_envelope_over_the_status_code(self) -> None:
        # Telegram answers a refused request with HTTP 400 *and* ok:false.
        with pytest.raises(ChannelRejected):
            protocol.parse_result(
                {"ok": False, "error_code": 400, "description": "Bad Request: chat not found"},
                status_code=400,
            )

    def test_rejects_a_body_that_is_not_an_object(self) -> None:
        with pytest.raises(ChannelUnavailable, match="not a JSON object"):
            protocol.parse_result([], status_code=200)  # type: ignore[arg-type]


class TestErrorClassification:
    @pytest.mark.parametrize(
        ("code", "description"),
        [
            (429, "Too Many Requests"),
            (500, "Internal Server Error"),
            (502, "Bad Gateway"),
        ],
    )
    def test_transient_failures_are_retryable(self, code: int, description: str) -> None:
        assert protocol.classify_error(code, description).retryable is True

    @pytest.mark.parametrize(
        "description",
        [
            "Forbidden: bot was blocked by the user",
            "Bad Request: chat not found",
            "Forbidden: bot was kicked from the group chat",
            "Bad Request: message is too long",
        ],
    )
    def test_permanent_refusals_are_not_retryable(self, description: str) -> None:
        # Retrying these five times only delays the dead letter an operator
        # needs to see.
        assert protocol.classify_error(403, description).retryable is False

    def test_an_invalid_token_is_a_configuration_fault(self) -> None:
        failure = protocol.classify_error(401, "Unauthorized: bot token is invalid")

        assert failure.retryable is False
        assert failure.reason == "unauthorized"


class TestMasking:
    def test_removes_a_bot_token_from_a_url(self) -> None:
        # Telegram puts the credential in the path, so logging a request URL
        # leaks it unless this is applied first.
        masked = protocol.mask_token(
            "https://api.telegram.org/bot123456789:AAEhBOweik6ad9r_ABC-def/sendMessage"
        )

        assert "AAEhBOweik6ad9r" not in masked
        assert masked.endswith("/bot<redacted>/sendMessage")

    def test_masks_the_webhook_secret_segment(self) -> None:
        masked = protocol.mask_webhook_url(
            "https://yuno.example/integrations/telegram/webhook/s3cr3t-p4th"
        )

        assert "s3cr3t-p4th" not in masked
        assert masked.endswith("/webhook/<redacted>")

    def test_leaves_an_ordinary_url_alone(self) -> None:
        assert protocol.mask_token("https://example.com/hello") == "https://example.com/hello"
