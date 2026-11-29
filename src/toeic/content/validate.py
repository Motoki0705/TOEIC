"""教材全体の整合性チェック（CI とサブエージェントの両方から使う）。"""

from __future__ import annotations

from toeic.content.loader import Content


def find_cycle(prereqs: dict[str, list[str]]) -> list[str] | None:
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {k: WHITE for k in prereqs}
    stack: list[str] = []

    def dfs(u: str) -> list[str] | None:
        color[u] = GRAY
        stack.append(u)
        for v in prereqs.get(u, []):
            if color.get(v) == GRAY:
                return stack[stack.index(v) :] + [v]
            if color.get(v) == WHITE:
                found = dfs(v)
                if found:
                    return found
        stack.pop()
        color[u] = BLACK
        return None

    for k in prereqs:
        if color[k] == WHITE:
            found = dfs(k)
            if found:
                return found
    return None


def validate_content(content: Content) -> list[str]:
    errors = list(content.errors)

    cat_ids = {c.id for c in content.categories}
    for kc in content.kcs.values():
        if kc.category not in cat_ids:
            errors.append(f"KC {kc.id}: 未定義のカテゴリ {kc.category}")
        for p in kc.prerequisites:
            if p not in content.kcs:
                errors.append(f"KC {kc.id}: 前提 {p} が存在しません")
            if p == kc.id:
                errors.append(f"KC {kc.id}: 自分自身を前提にしています")
    cycle = find_cycle({k: v.prerequisites for k, v in content.kcs.items()})
    if cycle:
        errors.append("KC の前提関係が循環しています: " + " → ".join(cycle))

    for _iid, rec in content.items.items():
        item, where = rec.item, f"{rec.path}:{rec.line}"
        if item.id != item.content_id():
            errors.append(f"{where}: id {item.id} が問題文から計算した {item.content_id()} と一致しません")
        for k in item.kcs:
            if k not in content.kcs:
                errors.append(f"{where}: 未定義の KC {k}")
        for k in item.distractor_kcs.values():
            if k not in content.kcs:
                errors.append(f"{where}: distractor_kcs に未定義の KC {k}")
        for s in item.senses:
            if s not in content.senses:
                errors.append(f"{where}: 未定義の語義 {s}")

    for lx in content.lexemes.values():
        ids = [s.id for s in lx.senses]
        if len(set(ids)) != len(ids):
            errors.append(f"語 {lx.id}: 語義 id が重複しています")
        for s in lx.senses:
            if not s.id.startswith(lx.id + "."):
                errors.append(f"語 {lx.id}: 語義 id {s.id} は {lx.id}.<番号> にしてください")
    return errors
