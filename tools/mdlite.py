"""A tiny, safe Markdown subset for the texts people write (descriptions, changelogs).

Understood: paragraphs, line breaks, bullet and numbered lists, headings (shown as small headings), **bold**,
*italic*, `code` and links to http(s) addresses ([text](https://...) or a bare https://... address). Links get
rel="nofollow noopener ugc". Everything else shows as plain text: the input is HTML-escaped before anything else, so
no HTML from a description reaches a page. Images become links (screenshots belong in the screenshot field).
"""

import html
import re

_LINK = re.compile(r"(!?)\[([^\]\n]{1,300})\]\((https?://[^\s()]{1,800})\)")
_BARE = re.compile(r"\bhttps?://(?:(?!&(?:lt|gt|quot|#x27);)[^\s]){2,800}")
_CODE = re.compile(r"`([^`\n]{1,300})`")
_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*|__(?=\S)(.+?)(?<=\S)__")
_ITALIC = re.compile(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])|(?<![\w_])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w_])")
_LIST = re.compile(r"^\s{0,3}([-*+]|\d{1,3}[.)])\s+(.*)$")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_REL = 'rel="nofollow noopener ugc"'


def _anchor(url, text):
    return f'<a href="{url}" {_REL}>{text}</a>'


def inline(text):
    """One line or paragraph of text to HTML (escaped, with the inline formatting)."""
    stash = []

    def keep(fragment):
        stash.append(fragment)
        return f"\x00{len(stash) - 1}\x00"

    text = html.escape(text.replace("\x00", ""), quote=True)
    text = _CODE.sub(lambda m: keep(f"<code>{m.group(1)}</code>"), text)
    text = _LINK.sub(lambda m: keep(_anchor(m.group(3), "image" if m.group(1) else m.group(2))), text)

    def bare(m):
        url = m.group(0)
        tail = ""
        while url and url[-1] in ".,;:!?)'":
            tail = url[-1] + tail
            url = url[:-1]
        return keep(_anchor(url, url)) + tail

    text = _BARE.sub(bare, text)
    text = _BOLD.sub(lambda m: f"<strong>{m.group(1) or m.group(2)}</strong>", text)
    text = _ITALIC.sub(lambda m: f"<em>{m.group(1) or m.group(2)}</em>", text)
    return re.sub(r"\x00(\d+)\x00", lambda m: stash[int(m.group(1))], text)


def render(text):
    """A whole text to HTML blocks."""
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)  # comments (GitHub's issue templates leave some)
    text = re.sub(r"<img\b[^>]*>", "", text, flags=re.I)  # pictures dragged into the text
    out, paragraph, items, ordered = [], [], [], False

    def flush():
        nonlocal paragraph, items
        if paragraph:
            out.append("<p>" + "<br>\n".join(inline(line) for line in paragraph) + "</p>")
            paragraph = []
        if items:
            tag = "ol" if ordered else "ul"
            out.append(f"<{tag}>" + "".join(f"<li>{inline(i)}</li>" for i in items) + f"</{tag}>")
            items = []

    for line in text.split("\n"):
        if not line.strip():
            flush()
            continue
        heading = _HEADING.match(line)
        item = _LIST.match(line)
        if heading:
            flush()
            out.append(f"<h3>{inline(heading.group(1))}</h3>")
        elif item:
            if paragraph:
                flush()
            is_ordered = item.group(1)[0].isdigit()
            if items and is_ordered != ordered:
                flush()
            ordered = is_ordered
            items.append(item.group(2))
        elif items and line.startswith((" ", "\t")):
            items[-1] += " " + line.strip()  # a list item that goes on on the next line
        else:
            if items:
                flush()
            paragraph.append(line.strip())
    flush()
    return "\n".join(out)


def no_mentions(html_text):
    """For GitHub comments and pull requests: @names in people's texts should not notify anyone."""
    return html_text.replace("@", "&#64;")
