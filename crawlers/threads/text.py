"""Strip the username and buttons from a Threads card before filtering.

A card's innerText is: handle, (topic), date, post text, "Translate", counts.
A handle such as "hanoi.review" would otherwise satisfy the filter's Hanoi condition.
"""

import re

_DATE_LINE = re.compile(r"^(\d{1,2}/\d{1,2}/\d{2,4}|\d+\s?(s|m|h|d|w|giây|phút|giờ|ngày|tuần))$", re.I)
_UI_LINE = re.compile(r"^(translate|dịch|follow|theo dõi|more|thêm|·|[\d.,]+\s?[KM]?)$", re.I)


def clean_card_text(text, url="", handle=""):
    if not handle:
        found = re.search(r"/@([^/]+)/", url or "")
        handle = found.group(1) if found else ""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if handle and lines and lines[0] == handle:
        lines = lines[1:]
    # The date can sit after a topic tag, so look at the first three lines.
    for index, line in enumerate(lines[:3]):
        if _DATE_LINE.match(line):
            lines = lines[:index] + lines[index + 1:]
            break
    while lines and _UI_LINE.match(lines[-1]):
        lines.pop()
    return "\n".join(lines)
