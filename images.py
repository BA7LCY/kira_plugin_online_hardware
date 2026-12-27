from __future__ import annotations

from core.chat.message_elements import Forward, Image, Reply


async def collect_images(event, ctx, *, limit: int = 3):
    """Collect direct and quoted images from the current message batch."""
    direct: list[Image] = []
    quoted: list[Image] = []
    messages = list(event.messages or [])
    if not messages:
        return []
    sender_id = getattr(messages[-1].sender, "user_id", None)
    target = getattr(event, "target_session", None)
    history_session_id = getattr(target, "sid", "") or event.sid

    async def scan(chain, destination, depth: int = 0, seen: set[str] | None = None):
        if depth > 6:
            return
        seen = set() if seen is None else seen
        for element in list(chain or []):
            if isinstance(element, Image):
                destination.append(element)
            elif isinstance(element, Reply):
                if element.message_id in seen:
                    continue
                seen.add(element.message_id)
                embedded = element.chain
                if embedded is None:
                    try:
                        record = await ctx.message_history.get_message(
                            session_id=history_session_id,
                            platform_message_id=element.message_id,
                            self_id=event.self_id,
                        )
                    except Exception:
                        record = None
                    if record is None:
                        if not direct:
                            raise ValueError("引用的图片不在当前会话的保留历史中，请直接附图")
                        continue
                    embedded = record.chain
                await scan(embedded, quoted, depth + 1, seen)
            elif isinstance(element, Forward):
                for nested in element.chains or []:
                    await scan(nested, destination, depth + 1, seen)

    for message in messages:
        same_sender = sender_id is None or getattr(message.sender, "user_id", None) == sender_id
        if not message.is_notice and same_sender:
            await scan(message.chain, direct)

    unique: list[Image] = []
    seen_images: set[tuple[str, str]] = set()
    for image in direct + quoted:
        identity = (image.file_type, image.file)
        if identity in seen_images:
            continue
        seen_images.add(identity)
        unique.append(image)
        if len(unique) >= limit:
            break
    return unique
