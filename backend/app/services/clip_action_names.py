"""Private library titles and search terms for recognized shots and demonstrations."""

from itertools import groupby


# Only shorten known action vocabulary. Never infer a body part from a selling point.
_SITES = ("眼下", "鼻翼", "脸颊", "下颌", "下巴", "额头")
_DETAILS = (*_SITES, "黑眼圈", "点涂", "涂抹", "抹开", "拍开", "单手", "双手", "手指", "粉扑", "色块")
_GENERIC = {"单手抹开", "双手抹开", "粉扑拍开", "展示美好", "痛点展示", "展示局部效果"}
_AREA = {"眼下遮瑕": "眼下", "面部遮瑕": "面部", "全脸底妆": "全脸"}


def _application(word: str) -> str | None:
    if word[:2] in ("点涂", "涂抹") and word[2:] in _SITES:
        return word[:2]
    return None


def _compact(words: list[str], category: str) -> list[str]:
    """Summarize consecutive applications without clipping a word or changing its order."""
    result = []
    for verb, items in groupby(words, _application):
        actions = list(items)
        if verb and len(set(actions)) >= 3:
            whole_face = category == "全脸底妆" and verb == "涂抹"
            result.append("全脸上妆" if whole_face else "多部位" + verb)
        else:
            result.extend(actions)
    if len(result) > 3 and result[0] == "指示遮瑕部位":
        result.pop(0)
    if len(result) > 4:
        result = list(dict.fromkeys(result))
    if len(result) > 4:
        result = [result[0], *result[-3:]]
    if category in _AREA and len(result) < 4 and set(result) <= _GENERIC:
        result.insert(0, _AREA[category])
    return result


def _describe(item: dict, category: str, members: list[dict], title: list[str] | None = None) -> None:
    words = item["name"].split("_")
    title = title or _compact(words, category)
    item["display_name"] = "_".join(title)
    # Keep the order stable across rebuilds. Index every original term, including
    # words omitted from the title. A part's purpose flows up, never down to a shot.
    terms = [*words, *title, category]
    if item.get("selling_point"):
        terms.append(item["selling_point"])
    terms.extend(t for t in _DETAILS if any(t in word for word in words))
    terms.extend(t for member in members for t in member["search_terms"])
    item["search_terms"] = list(dict.fromkeys(terms))


def add_library_names(group: dict) -> None:
    """Keep the original name and ordered children intact for export and matching."""
    parts = group.get("parts", [])
    if not parts:
        category = group["category"][-1]
        for shot in group["children"]:
            _describe(shot, category, [])
        _describe(group, category, group["children"])
        return

    title = []
    for part in parts:
        add_library_names(part)
        words = part["display_name"].split("_")
        if part["name"] != "展示美好" and words[-1] == "展示美好":
            words.pop()
        title.extend(words if len(words) < 3 else [words[0], words[-1]])
    if len(title) > 4:
        title = [*title[:2], *title[-2:]]
    _describe(group, group["category"][-1], parts, title)
