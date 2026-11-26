"""受控报告章节派送领域核心。

这里不依赖 Web 层，报告生成器和报告分发服务都委托到本对象，保证：

* 授权按“接收方 + 实验 + 章节”匹配，同名章节不会跨实验串用；
* 派送副本深拷贝同一次生成的章节快照和授权依据，后续修改报告不影响已生成副本；
* 签收回执独立保存，撤回授权后历史签收仍可核对；
* 撤回后新建派送单重新计算授权，旧副本只保留其生成/领取时的依据。
"""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Iterable

from app.services.base import BaseModuleService
from app.store import store


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def next_id(table: str) -> int:
    rows = store.rows(table)
    return max((int(row.get("id", 0) or 0) for row in rows), default=0) + 1


def norm_text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def norm_version(value: Any) -> Any:
    """把 v1/V1 归一到 1；无法识别的版次标签保持原值。"""
    if value is None or value == "":
        return None
    if isinstance(value, int):
        return value
    text = norm_text(value)
    if text.isdigit():
        return int(text)
    if len(text) > 1 and text[0].lower() == "v" and text[1:].isdigit():
        return int(text[1:])
    return text


def digest_object(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


ATTRIBUTION_KEYS = {
    "attribution",
    "attribution_detail",
    "attribution_details",
    "attr",
    "归因",
    "归因明细",
    "归因章节",
    "归因分析",
}
SIGNIFICANCE_KEYS = {
    "significance",
    "public_significance",
    "sig",
    "显著性",
    "公共显著性",
    "显著性章节",
    "显著性检验",
}
METRIC_KEYS = {"metric", "metrics", "metric_detail", "指标", "指标章节", "指标明细", "指标结果"}
SUMMARY_KEYS = {"summary", "overview", "摘要", "报告摘要", "概览", "结论"}
BACKGROUND_KEYS = {"background", "背景", "实验背景", "背景章节"}

CANONICAL_ALIASES = {
    "attribution": ATTRIBUTION_KEYS,
    "significance": SIGNIFICANCE_KEYS,
    "metric": METRIC_KEYS,
    "summary": SUMMARY_KEYS,
    "background": BACKGROUND_KEYS,
}

REVOKED_VALUES = {"已撤回", "已撤销", "已收回", "已失效", "revoked", "withdrawn", "canceled", "cancelled"}
DENIED_VALUES = {"deny", "denied", "拒绝", "禁止"}
ACTIVE_COPY_STATUSES = {"排队中", "待领取", "待派送", "已领取", "待发送"}
TERMINAL_COPY_STATUSES = {"已送达", "已签收", "已确认", "送达失败", "已作废", "已拦截", "已收回", "已取消"}

GRANT_TABLES = (
    "report_chapter_grant",
    "report_chapter_grants",
    "chapter_grants",
    "chapter_grant",
    "report_permissions",
    "chapter_permissions",
    "report_chapter_permission",
    "report_chapter_permissions",
    "chapter_authorizations",
    "report_chapter_authorizations",
    "report_chapter_scopes",
    "user_chapter_grants",
)


class ControlledReportService(BaseModuleService):
    MODULE = "report_dist"
    ENTITY = "受控报告派送"

    # ---------- 基础解析 ----------

    def _payload(self, args: tuple[Any, ...], kwargs: dict[str, Any],
                 names: tuple[str, ...] = ()) -> dict[str, Any]:
        data: dict[str, Any] = {}
        for index, arg in enumerate(args):
            if isinstance(arg, dict):
                data.update(arg)
            elif index < len(names):
                data[names[index]] = arg
        data.update(kwargs)
        return data

    def _first(self, data: dict[str, Any], *names: str, default: Any = None) -> Any:
        for name in names:
            if name in data and data[name] is not None and data[name] != "":
                return data[name]
        return default

    def resolve_report(self, ref: Any = None, **kwargs: Any) -> dict[str, Any] | None:
        if isinstance(ref, dict):
            return ref
        report_id = self._first(kwargs, "report_id", "id", "entry_id")
        code = self._first(kwargs, "report_code", "报告编码", "code")
        if ref is not None and report_id is None and code is None:
            if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
                report_id = int(ref)
            else:
                code = norm_text(ref)
        if report_id is not None:
            row = store.find("report_gen", int(report_id))
            if row is not None:
                return row
        if code:
            return next(
                (r for r in store.rows("report_gen") if norm_text(r.get("报告编码")) == norm_text(code)),
                None,
            )
        return None

    def _report_code(self, report: dict[str, Any]) -> str:
        return norm_text(report.get("报告编码") or report.get("report_code") or report.get("code"))

    def _experiment_code(self, report: dict[str, Any]) -> str:
        return norm_text(report.get("实验编码") or report.get("experiment_code") or report.get("exp_code"))

    def canonical_chapter_key(self, value: Any) -> str:
        if isinstance(value, dict):
            value = self._chapter_selector(value)
        text = norm_text(value)
        low = text.lower()
        if low.startswith("metric:") or low.startswith("指标:"):
            code = text.split(":", 1)[1].strip()
            return f"metric:{code}"
        for canonical, aliases in CANONICAL_ALIASES.items():
            if text in aliases or low in {a.lower() for a in aliases}:
                return canonical
            if canonical in {"metric", "significance", "attribution"} and low == canonical:
                return canonical
        return text

    def _chapter_selector(self, chapter: dict[str, Any]) -> Any:
        return (
            chapter.get("chapter_key")
            or chapter.get("key")
            or chapter.get("canonical_key")
            or chapter.get("chapter_code")
            or chapter.get("code")
            or chapter.get("chapter_id")
            or chapter.get("id")
            or chapter.get("chapter_name")
            or chapter.get("name")
            or chapter.get("title")
            or chapter.get("章节标识")
            or chapter.get("章节编码")
            or chapter.get("章节名称")
            or ""
        )

    def _chapter_matches(self, chapter: dict[str, Any], selector: Any) -> bool:
        if selector is None or selector == "":
            return False
        wanted_key = self.canonical_chapter_key(selector)
        chapter_key = self.canonical_chapter_key(chapter.get("chapter_key") or chapter.get("key"))
        candidates = [
            chapter_key,
            norm_text(chapter.get("chapter_key")),
            norm_text(chapter.get("key")),
            norm_text(chapter.get("chapter_code")),
            norm_text(chapter.get("code")),
            norm_text(chapter.get("chapter_id")),
            norm_text(chapter.get("id")),
            norm_text(chapter.get("chapter_name")),
            norm_text(chapter.get("name")),
            norm_text(chapter.get("title")),
            norm_text(chapter.get("章节编码")),
            norm_text(chapter.get("章节名称")),
        ]
        wanted_values = {norm_text(selector), wanted_key, self.canonical_chapter_key(selector)}
        if wanted_key == "metric":
            if chapter_key == "metric" or str(chapter_key).startswith("metric:"):
                return True
        if wanted_key in SIGNIFICANCE_KEYS and chapter_key == "significance":
            return True
        if wanted_key in ATTRIBUTION_KEYS and chapter_key == "attribution":
            return True
        return any(norm_text(c) in wanted_values or self.canonical_chapter_key(c) == wanted_key for c in candidates if c)

    # ---------- 章节目录与版次快照 ----------

    def chapter_catalog(self, report_ref: Any = None, **kwargs: Any) -> list[dict[str, Any]]:
        report = self.resolve_report(report_ref, **kwargs)
        if report is None:
            return []
        exp = self._experiment_code(report)
        code = self._report_code(report)
        chapters: list[dict[str, Any]] = []

        custom = report.get("章节定义") or report.get("chapter_definitions") or report.get("available_chapters")
        if isinstance(custom, list):
            for item in custom:
                ch = self._coerce_chapter(item, exp, code)
                if ch:
                    chapters.append(ch)

        def add_standard(key: str, name: str, permission: str, public: bool, payload: Any = None,
                         metric_codes: list[str] | None = None) -> None:
            if any(self._chapter_matches(c, key) or self._chapter_matches(c, name) for c in chapters):
                return
            chapters.append({
                "chapter_key": key,
                "canonical_key": self.canonical_chapter_key(key),
                "chapter_code": f"CH-{key.upper().replace(':', '-')}",
                "chapter_name": name,
                "title": name,
                "experiment_code": exp,
                "report_code": code,
                "visibility": "public" if public else "granted",
                "public": public,
                "required_permission": permission,
                "metric_codes": metric_codes or [],
                "payload": payload,
            })

        add_standard("summary", "报告摘要", "report:read", True)
        add_standard("background", "实验背景", "report:read", True)

        sig_rows = [
            r for r in store.rows("significance_test")
            if not exp or norm_text(r.get("实验编码")) == exp
        ]
        tested = [r for r in sig_rows if r.get("status") == "已检验"] or sig_rows
        for row in tested:
            metric_code = norm_text(row.get("指标编码") or row.get("id"))
            key = f"metric:{metric_code}"
            add_standard(
                key,
                f"指标章节·{metric_code}",
                "metric:read",
                False,
                payload=copy.deepcopy(row),
                metric_codes=[metric_code],
            )

        metric_rows = [
            r for r in store.rows("metric_compute")
            if not exp or exp in norm_text(r.get("实验编码")) or metric_code_in_row(r, exp)
        ]
        for row in metric_rows:
            metric_code = norm_text(row.get("指标编码") or row.get("id"))
            key = f"metric:{metric_code}"
            if not any(c.get("chapter_key") == key for c in chapters):
                add_standard(key, f"指标章节·{metric_code}", "metric:read", False,
                             payload=copy.deepcopy(row), metric_codes=[metric_code])

        add_standard("significance", "公共显著性", "significance:read", True,
                     payload=copy.deepcopy(tested),
                     metric_codes=[norm_text(r.get("指标编码")) for r in tested if r.get("指标编码")])

        attr_rows = [
            r for r in store.rows("attr_analysis")
            if not exp or norm_text(r.get("实验编码")) == exp
        ]
        attributed = [r for r in attr_rows if r.get("status") == "已归因"] or attr_rows
        add_standard("attribution", "归因明细", "attribution:detail", False,
                     payload=copy.deepcopy(attributed))
        return chapters

    def _coerce_chapter(self, item: Any, exp: str, report_code: str) -> dict[str, Any] | None:
        if isinstance(item, str):
            key = self.canonical_chapter_key(item)
            return {
                "chapter_key": key,
                "canonical_key": self.canonical_chapter_key(key),
                "chapter_code": f"CH-{digest_object(item)[:10]}",
                "chapter_name": item,
                "title": item,
                "experiment_code": exp,
                "report_code": report_code,
                "visibility": "public" if key in SIGNIFICANCE_KEYS | SUMMARY_KEYS | BACKGROUND_KEYS else "granted",
                "public": key in SIGNIFICANCE_KEYS | SUMMARY_KEYS | BACKGROUND_KEYS,
                "required_permission": "attribution:detail" if key in ATTRIBUTION_KEYS else "report:read",
                "metric_codes": [],
                "payload": None,
            }
        if not isinstance(item, dict):
            return None
        ch = copy.deepcopy(item)
        selector = self._chapter_selector(ch)
        key = norm_text(ch.get("chapter_key") or ch.get("key")) or self.canonical_chapter_key(selector)
        ch["chapter_key"] = key
        ch["canonical_key"] = self.canonical_chapter_key(key or selector)
        ch.setdefault("chapter_name", ch.get("name") or ch.get("title") or selector)
        ch.setdefault("title", ch.get("chapter_name"))
        ch.setdefault("chapter_code", ch.get("code") or ch.get("chapter_id") or f"CH-{digest_object(ch)[:10]}")
        ch["experiment_code"] = exp
        ch["report_code"] = report_code
        ch.setdefault("metric_codes", [])
        if isinstance(ch.get("metric_codes"), str):
            ch["metric_codes"] = [x.strip() for x in ch["metric_codes"].split(",") if x.strip()]
        ch.setdefault("required_permission",
                      "attribution:detail" if ch["canonical_key"] == "attribution" else "report:read")
        ch.setdefault("public", ch.get("visibility") == "public" or ch["canonical_key"] == "significance")
        ch.setdefault("visibility", "public" if ch.get("public") else "granted")
        return ch

    def select_chapters(self, report_ref: Any = None, chapters: Any = None, **kwargs: Any) -> dict[str, Any]:
        data = self._payload((), kwargs)
        report = self.resolve_report(report_ref, **kwargs)
        if report is None:
            return {"ok": False, "message": "报告不存在", "selected_chapters": []}
        selected = chapters if chapters is not None else self._first(data, "selected_chapters", "chapter_keys", "章节选择", "chapters")
        if isinstance(selected, str):
            selected = [x.strip() for x in selected.replace("，", ",").split(",") if x.strip()]
        if selected is None:
            selected = []
        report["selected_chapters"] = list(selected)
        report["章节选择"] = list(selected)
        return {
            "ok": True,
            "message": f"已选择 {len(selected)} 个章节",
            "report_code": self._report_code(report),
            "selected_chapters": list(selected),
            "entry": report,
        }

    choose_chapters = select_chapters
    configure_chapters = select_chapters
    select_report_chapters = select_chapters
    select_chapter = select_chapters
    select_chapter_scopes = select_chapters
    choose_report_chapters = select_chapters

    def _resolve_selected_chapters(
        self,
        report: dict[str, Any],
        selected: Any = None,
        supplied: Any = None,
    ) -> list[dict[str, Any]]:
        exp = self._experiment_code(report)
        code = self._report_code(report)
        available = self.chapter_catalog(report)
        if supplied:
            supplied_chapters = [self._coerce_chapter(x, exp, code) for x in supplied]
            available = [c for c in supplied_chapters if c] + available

        if selected is None:
            selected = report.get("selected_chapters") or report.get("章节选择")
        if selected is None:
            # 未显式勾选时评估报告可用的全部章节；未授权章节会进入 excluded，
            # 这样派送前仍能看到“哪一章被拒绝/排除”，而不是静默消失。
            selected = [c.get("chapter_key") for c in available if c.get("chapter_key")]
        if isinstance(selected, str):
            selected = [x.strip() for x in selected.replace("，", ",").split(",") if x.strip()]

        resolved: list[dict[str, Any]] = []
        used_keys: set[str] = set()

        def append_ch(ch: dict[str, Any]) -> None:
            key = norm_text(ch.get("chapter_key")) or digest_object(ch)
            if key in used_keys:
                return
            used_keys.add(key)
            resolved.append(ch)

        for selector in selected or []:
            # metric 是章节组：展开为本次报告中的全部指标章节。
            if self.canonical_chapter_key(selector) == "metric":
                metric_matches = [c for c in available if self._chapter_matches(c, "metric")]
                for ch in metric_matches:
                    append_ch(ch)
                # metric 是章节组；报告没有指标章节时不应构造一个幻影“指标”章节。
                continue
            match = next((c for c in available if self._chapter_matches(c, selector)), None)
            if match is None:
                match = self._coerce_chapter(selector, exp, code)
            if match is not None:
                append_ch(match)
        return resolved

    def build_version(
        self,
        report_ref: Any = None,
        selected_chapters: Any = None,
        version: Any = None,
        supplied_chapters: Any = None,
        persist: bool = True,
        **kwargs: Any,
    ) -> dict[str, Any]:
        data = self._payload((), kwargs)
        report = self.resolve_report(report_ref, **kwargs)
        if report is None:
            return {"ok": False, "message": "报告不存在"}
        selected = selected_chapters if selected_chapters is not None else self._first(
            data, "chapters", "selected", "章节选择", "selected_chapters")
        supplied = supplied_chapters if supplied_chapters is not None else self._first(
            data, "chapter_definitions", "supplied_chapters")
        chapters = self._resolve_selected_chapters(report, selected, supplied)

        requested_version = norm_version(version if version is not None else self._first(data, "report_version", "version", "报告版次", "版次"))
        versions = [v for v in store.rows("report_versions") if v.get("report_code") == self._report_code(report)]
        if requested_version is None:
            numeric = [int(v.get("version_no", 0)) for v in versions if str(v.get("version_no", "")).isdigit() or isinstance(v.get("version_no"), int)]
            version_no = max(numeric, default=int(report.get("version_no", 0) or 0)) + 1
            version_value = version_no
        elif isinstance(requested_version, int):
            version_no = requested_version
            version_value = requested_version
        else:
            version_no = len(versions) + 1
            version_value = requested_version

        ts = now_iso()
        snap_chapters = copy.deepcopy(chapters)
        for ch in snap_chapters:
            ch["report_code"] = self._report_code(report)
            ch["experiment_code"] = self._experiment_code(report)
            ch["report_version"] = version_value
            ch["generated_at"] = ts
            ch["digest"] = digest_object({
                "key": ch.get("chapter_key"),
                "code": ch.get("chapter_code"),
                "name": ch.get("chapter_name"),
                "content": ch.get("content") or ch.get("payload"),
                "metric_codes": ch.get("metric_codes") or [],
            })
        manifest = [{
            "chapter_key": c.get("chapter_key"),
            "canonical_key": c.get("canonical_key"),
            "chapter_code": c.get("chapter_code"),
            "chapter_name": c.get("chapter_name"),
            "experiment_code": c.get("experiment_code"),
            "report_version": version_value,
            "metric_codes": c.get("metric_codes") or [],
            "digest": c.get("digest"),
        } for c in snap_chapters]
        row = {
            "id": next_id("report_versions"),
            "report_code": self._report_code(report),
            "报告编码": self._report_code(report),
            "experiment_code": self._experiment_code(report),
            "实验编码": self._experiment_code(report),
            "experiment_owner": report.get("实验负责人") or report.get("负责人") or report.get("owner") or "",
            "report_version": version_value,
            "报告版次": version_value,
            "版次": version_value,
            "version_no": version_no,
            "generated_at": ts,
            "chapters": snap_chapters,
            "chapter_manifest": manifest,
            "chapter_keys": [c.get("chapter_key") for c in manifest],
            "chapter_names": [c.get("chapter_name") for c in manifest],
            "version_digest": digest_object(manifest),
        }
        if persist:
            # 同版次重复生成时返回既有不可变快照，避免“同次报告”出现两个内容版本。
            existing = next((v for v in versions if v.get("report_version") == version_value), None)
            if existing is not None:
                return {"ok": True, "version": existing, "entry": existing, "created": False}
            store.rows("report_versions").append(row)
            report["report_version"] = version_value
            report["报告版次"] = version_value
            report["版次"] = version_value
            report["current_version"] = version_value
            report["章节快照"] = copy.deepcopy(snap_chapters)
            report["chapter_manifest"] = copy.deepcopy(manifest)
        return {"ok": True, "version": row, "entry": row, "created": True}

    def get_version(self, report_ref: Any = None, version: Any = None, **kwargs: Any) -> dict[str, Any] | None:
        report = self.resolve_report(report_ref, **kwargs)
        if report is None:
            return None
        code = self._report_code(report)
        wanted = norm_version(version if version is not None else self._first(kwargs, "report_version", "报告版次", "版次"))
        versions = [v for v in store.rows("report_versions") if v.get("report_code") == code]
        if wanted is None:
            current = report.get("report_version") or report.get("报告版次")
            if current is not None:
                wanted = norm_version(current)
            elif versions:
                return versions[-1]
            else:
                return None
        found = next((v for v in versions if norm_version(v.get("report_version")) == wanted), None)
        if found is not None:
            return found
        # 兼容旧报告：只有行内快照时，把它视为当前版次。
        snapshot = report.get("章节快照")
        if isinstance(snapshot, list) and (wanted is None or norm_version(report.get("报告版次")) == wanted):
            return {
                "report_code": code,
                "报告编码": code,
                "experiment_code": self._experiment_code(report),
                "report_version": wanted or report.get("报告版次") or 1,
                "报告版次": wanted or report.get("报告版次") or 1,
                "chapters": copy.deepcopy(snapshot),
                "chapter_manifest": report.get("chapter_manifest") or [],
            }
        return None

    def revise_chapters(self, report_ref: Any = None, chapters: Any = None, **kwargs: Any) -> dict[str, Any]:
        """修改报告当前章节定义；不触碰已生成版次、副本和回执。"""
        report = self.resolve_report(report_ref, **kwargs)
        if report is None:
            return {"ok": False, "message": "报告不存在"}
        data = self._payload((), kwargs)
        if chapters is None:
            chapters = self._first(data, "chapter_definitions", "available_chapters", "chapters")
        report["章节定义"] = copy.deepcopy(chapters or [])
        report["chapter_definitions"] = copy.deepcopy(chapters or [])
        report["draft_revised_at"] = now_iso()
        report["章节修改次数"] = int(report.get("章节修改次数", 0) or 0) + 1
        return {"ok": True, "message": "报告章节已修改；已生成派送副本和签收保持不变", "entry": report}

    generate_version = build_version
    create_report_version = build_version

    # ---------- 授权 ----------

    def _grant_rows(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        seen_ids: set[tuple[str, Any]] = set()
        for table in GRANT_TABLES:
            for row in store.rows(table):
                marker = (table, row.get("id", id(row)))
                if marker in seen_ids:
                    continue
                seen_ids.add(marker)
                rows.append(row)
        return rows

    def _normalize_extra_grants(self, grants: Any, default_principal: str = "",
                               default_exp: str = "") -> list[dict[str, Any]]:
        if grants is None:
            return []
        if isinstance(grants, str):
            return [{
                "principal": default_principal,
                "receiver": default_principal,
                "experiment_code": default_exp,
                "scope": grants,
                "chapter_key": self.canonical_chapter_key(grants),
                "basis": "调用时传入授权",
            }]
        if isinstance(grants, dict):
            if any(k in grants for k in ("principal", "receiver", "接收方", "scope", "permission", "chapter_key")):
                row = copy.deepcopy(grants)
                row.setdefault("principal", default_principal)
                row.setdefault("receiver", row.get("principal") or default_principal)
                row.setdefault("experiment_code", default_exp)
                return [row]
            rows: list[dict[str, Any]] = []
            if default_principal:
                # 接收方上下文中的映射是 {实验编码: 范围}。
                for exp, scopes in grants.items():
                    rows.extend(self._normalize_extra_grants(scopes, default_principal, norm_text(exp) or default_exp))
            else:
                for principal, value in grants.items():
                    if isinstance(value, dict) and not any(k in value for k in ("scope", "permission", "chapters", "chapter_key")):
                        for exp, scopes in value.items():
                            rows.extend(self._normalize_extra_grants(scopes, principal, exp))
                    else:
                        rows.extend(self._normalize_extra_grants(value, principal, default_exp))
            return rows
        if isinstance(grants, (list, tuple, set)):
            rows = []
            for item in grants:
                if isinstance(item, dict):
                    row = copy.deepcopy(item)
                    row.setdefault("principal", default_principal)
                    row.setdefault("receiver", row.get("principal") or default_principal)
                    row.setdefault("experiment_code", default_exp)
                    rows.append(row)
                else:
                    rows.extend(self._normalize_extra_grants(item, default_principal, default_exp))
            return rows
        return []

    def grant_chapter(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        data = self._payload(args, kwargs, ("principal", "experiment_code", "chapter", "scope"))
        grant_list = data.get("grants")
        if grant_list is not None:
            created = [self.grant_chapter(**(g if isinstance(g, dict) else {"principal": g})) for g in grant_list]
            return {"ok": all(x.get("ok") for x in created), "grants": created, "items": created}

        principal = self._first(data, "principal", "receiver", "subject", "user", "username", "name", "接收方", "被授权人", "使用人")
        exp = self._first(data, "experiment_code", "exp_code", "实验编码", "experiment")
        multi_chapters = self._first(data, "chapters", "chapter_keys", "scopes", "permissions", "权限范围列表")
        if isinstance(multi_chapters, (list, tuple, set)) and multi_chapters:
            created = []
            for chapter in multi_chapters:
                item = dict(data)
                item.pop("chapters", None)
                item.pop("chapter_keys", None)
                item.pop("scopes", None)
                item["chapter"] = chapter
                created.append(self.grant_chapter(**item))
            return {"ok": all(x.get("ok") for x in created), "grants": created, "items": created,
                    "grant": created[-1] if created else None}

        chapter = self._first(data, "chapter", "chapter_key", "chapter_code", "chapter_name", "章节", "章节编码", "章节名称", "scope_value")
        scope = self._first(data, "scope", "permission", "权限", "权限范围", "授权范围", default=chapter)
        if not principal or not exp or not (chapter or scope):
            return {"ok": False, "message": "授权缺少接收方、实验编码或章节/范围"}
        row = {
            "id": next_id("report_chapter_grant"),
            "grant_id": "",
            "principal": norm_text(principal),
            "receiver": norm_text(principal),
            "接收方": norm_text(principal),
            "experiment_code": norm_text(exp),
            "实验编码": norm_text(exp),
            "chapter_key": self.canonical_chapter_key(chapter or scope),
            "chapter_code": norm_text(data.get("chapter_code") or data.get("章节编码")),
            "chapter_name": norm_text(data.get("chapter_name") or data.get("章节名称") or chapter),
            "scope": norm_text(scope or chapter),
            "permission": norm_text(data.get("permission") or scope or chapter),
            "effect": norm_text(data.get("effect") or "allow") or "allow",
            "status": "有效",
            "granted_at": now_iso(),
            "grant_basis": norm_text(data.get("basis") or data.get("grant_basis") or data.get("依据") or "章节授权"),
            "basis": norm_text(data.get("basis") or data.get("grant_basis") or data.get("依据") or "章节授权"),
        }
        row["grant_id"] = f"GRANT-{row['id']:04d}"
        store.rows("report_chapter_grant").append(row)
        result = dict(row)
        result.update({"ok": True, "message": "章节授权已登记", "grant": row, "entry": row})
        return result

    # 常见命名别名。
    add_grant = grant_chapter
    create_grant = grant_chapter
    assign_chapter_grant = grant_chapter
    grant_permission = grant_chapter
    grant_chapter_access = grant_chapter
    grant_chapters = grant_chapter
    configure_grants = grant_chapter

    def list_chapter_grants(self, principal: Any = None, experiment_code: Any = None,
                            active_only: bool = False, **kwargs: Any) -> list[dict[str, Any]]:
        data = self._payload((), kwargs)
        if isinstance(principal, dict):
            data.update(principal)
            principal = None
        principal = principal or self._first(data, "principal", "receiver", "接收方")
        experiment_code = experiment_code or self._first(data, "experiment_code", "实验编码")
        rows = self._grant_rows()
        if principal:
            p = norm_text(principal)
            rows = [g for g in rows if self._grant_principal(g) == p]
        if experiment_code:
            e = norm_text(experiment_code)
            rows = [g for g in rows if self._grant_experiment(g) == e]
        if active_only:
            rows = [g for g in rows if self._grant_active(g)]
        return rows

    list_grants = list_chapter_grants

    def _grant_principal(self, grant: dict[str, Any]) -> str:
        return norm_text(grant.get("principal") or grant.get("receiver") or grant.get("subject")
                         or grant.get("user") or grant.get("name") or grant.get("接收方")
                         or grant.get("被授权人"))

    def _grant_experiment(self, grant: dict[str, Any]) -> str:
        return norm_text(grant.get("experiment_code") or grant.get("实验编码") or grant.get("exp_code"))

    def _grant_active(self, grant: dict[str, Any]) -> bool:
        status = norm_text(grant.get("status")).lower()
        effect = norm_text(grant.get("effect")).lower()
        return (
            status not in {x.lower() for x in REVOKED_VALUES}
            and not grant.get("revoked_at")
            and effect not in DENIED_VALUES
        )

    def _grant_scopes(self, grant: dict[str, Any]) -> list[str]:
        values = [
            grant.get("scope"), grant.get("permission"), grant.get("permissions"),
            grant.get("chapter_key"),
            grant.get("chapter_code"), grant.get("chapter_name"), grant.get("chapter"),
            grant.get("chapters"), grant.get("chapter_keys"), grant.get("scopes"),
            grant.get("actions"), grant.get("permissions_list"),
            grant.get("authorized_chapters"), grant.get("allowed_chapters"),
            grant.get("权限范围"), grant.get("授权范围"), grant.get("章节"), grant.get("章节权限"),
        ]
        scopes: list[str] = []
        for value in values:
            if isinstance(value, (list, tuple, set)):
                scopes.extend(norm_text(v) for v in value)
            elif value:
                scopes.append(norm_text(value))
        return scopes

    def _grant_covers(self, grant: dict[str, Any], chapter: dict[str, Any]) -> bool:
        ch_key = norm_text(chapter.get("chapter_key"))
        canonical = norm_text(chapter.get("canonical_key") or self.canonical_chapter_key(ch_key))
        for scope in self._grant_scopes(grant):
            if not scope:
                continue
            low = scope.lower()
            segments = [seg for seg in low.replace("_", ":").replace("-", ":").replace("：", ":").split(":") if seg]
            if scope in {"*", "all", "全部", "所有章节"} or low in {"*", "report:*", "chapter:*"}:
                return True
            if any(self.canonical_chapter_key(seg) == canonical for seg in segments if seg):
                return True
            if scope in {"public", "report:public", "公开", "公开范围", "公共范围"} or low in {"public", "report:public"}:
                # 公开范围覆盖摘要/背景/指标/公共显著性；归因等受限章节仍需另授。
                if canonical != "attribution" and chapter.get("required_permission") != "attribution:detail":
                    return True
            if scope in {"metric", "metrics", "metric:read", "指标", "指标章节"} and (
                canonical == "metric" or ch_key.startswith("metric:")
            ):
                return True
            if scope in {"significance", "significance:read", "公共显著性", "显著性"} and canonical == "significance":
                return True
            if scope in {"attribution", "attribution:detail", "归因", "归因明细"} and canonical == "attribution":
                return True
            if self._chapter_matches(chapter, scope):
                return True
        return False

    def authorize_chapters(
        self,
        principal: str,
        experiment_code: str,
        chapters: list[dict[str, Any]],
        extra_grants: list[dict[str, Any]] | None = None,
        allow_public: bool = True,
    ) -> dict[str, Any]:
        p = norm_text(principal)
        exp = norm_text(experiment_code)
        grants = self._grant_rows() + list(extra_grants or [])
        allowed: list[dict[str, Any]] = []
        excluded: list[dict[str, Any]] = []

        for chapter in chapters:
            active_basis: list[dict[str, Any]] = []
            revoked_match: dict[str, Any] | None = None
            cross_experiment: dict[str, Any] | None = None
            explicit_deny: dict[str, Any] | None = None

            for grant in grants:
                if self._grant_principal(grant) != p:
                    continue
                grant_exp = self._grant_experiment(grant)
                if grant_exp != exp:
                    if self._grant_covers(grant, chapter):
                        cross_experiment = grant
                    continue
                if not self._grant_covers(grant, chapter):
                    continue
                if norm_text(grant.get("effect")).lower() in DENIED_VALUES:
                    explicit_deny = grant
                elif self._grant_active(grant):
                    active_basis.append({
                        "grant_id": grant.get("grant_id") or grant.get("id"),
                        "scope": grant.get("scope") or grant.get("permission") or grant.get("chapter_key"),
                        "basis": grant.get("basis") or grant.get("grant_basis") or "章节授权",
                        "granted_at": grant.get("granted_at"),
                        "experiment_code": exp,
                        "status": grant.get("status") or "有效",
                    })
                else:
                    revoked_match = grant

            canonical = norm_text(chapter.get("canonical_key") or self.canonical_chapter_key(chapter.get("chapter_key")))
            is_public = bool(chapter.get("public")) or canonical == "significance"
            if active_basis and explicit_deny is None:
                delivered = copy.deepcopy(chapter)
                delivered["authorization_basis"] = active_basis
                allowed.append(delivered)
            elif explicit_deny is not None:
                excluded.append(self._exclusion(chapter, "explicit_deny", "授权被明确拒绝", explicit_deny))
            elif revoked_match is not None:
                excluded.append(self._exclusion(chapter, "grant_revoked", "章节授权已撤回", revoked_match))
            elif allow_public and is_public:
                delivered = copy.deepcopy(chapter)
                delivered["authorization_basis"] = [{
                    "grant_id": "BUILTIN-PUBLIC",
                    "scope": "public_significance",
                    "basis": "公共显著性默认向本次接收方公开",
                    "experiment_code": exp,
                }]
                allowed.append(delivered)
            elif cross_experiment is not None:
                item = self._exclusion(chapter, "experiment_scope_mismatch",
                                       "授权属于其他实验，同名章节不得跨实验使用", cross_experiment)
                item["authorized_experiment_code"] = self._grant_experiment(cross_experiment)
                excluded.append(item)
            else:
                excluded.append(self._exclusion(chapter, "missing_grant", "接收方未获得该实验章节授权", None))

        return {"allowed": allowed, "excluded": excluded}

    def _exclusion(self, chapter: dict[str, Any], reason: str, message: str,
                   grant: dict[str, Any] | None) -> dict[str, Any]:
        return {
            "chapter_key": chapter.get("chapter_key"),
            "canonical_key": chapter.get("canonical_key"),
            "chapter_code": chapter.get("chapter_code"),
            "chapter_name": chapter.get("chapter_name"),
            "experiment_code": chapter.get("experiment_code"),
            "reason": reason,
            "reason_message": message,
            "required_permission": chapter.get("required_permission"),
            "grant_id": (grant or {}).get("grant_id") or (grant or {}).get("id"),
        }

    def revoke_chapter_grant(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        data = self._payload(args, kwargs, ("grant_id", "principal", "experiment_code", "chapter"))
        grant_ref = self._first(data, "grant_id", "id", default=args[0] if args and not isinstance(args[0], dict) else None)
        principal = self._first(data, "principal", "receiver", "接收方")
        exp = self._first(data, "experiment_code", "实验编码")
        chapter = self._first(data, "chapter", "chapter_key", "chapter_name", "章节")
        reason = self._first(data, "reason", "原因", default="章节权限撤回")

        grants = self._grant_rows()
        targets: list[dict[str, Any]] = []
        if grant_ref is not None:
            text = norm_text(grant_ref)
            targets = [g for g in grants if norm_text(g.get("grant_id")) == text or norm_text(g.get("id")) == text]
        else:
            for grant in grants:
                if principal and self._grant_principal(grant) != norm_text(principal):
                    continue
                if exp and self._grant_experiment(grant) != norm_text(exp):
                    continue
                if chapter and not self._grant_covers(grant, {"chapter_key": self.canonical_chapter_key(chapter),
                                                               "canonical_key": self.canonical_chapter_key(chapter)}):
                    continue
                if self._grant_active(grant):
                    targets.append(grant)
        if not targets:
            return {"ok": False, "message": "没有找到可撤回的有效章节授权", "conflicts": []}

        revoked_keys: set[tuple[str, str]] = set()
        for grant in targets:
            grant["status"] = "已撤回"
            grant["revoked_at"] = now_iso()
            grant["revoke_reason"] = reason
            revoked_keys.add((self._grant_experiment(grant), self._grant_principal(grant)))

        conflicts: list[dict[str, Any]] = []
        for exp_code, p in revoked_keys:
            for copy in self.list_copies(receiver=p):
                if exp_code and norm_text(copy.get("experiment_code") or copy.get("实验编码")) != exp_code:
                    continue
                copy_conflicts = self.copy_conflicts(copy)
                if copy_conflicts and copy.get("status") in ACTIVE_COPY_STATUSES:
                    copy["authorization_conflict"] = True
                    copy["conflict_status"] = "撤回冲突待处理"
                    conflict_row = {
                        "id": next_id("revocation_conflicts"),
                        "conflict_id": f"CF-{copy.get('id')}-{next_id('revocation_conflicts')}",
                        "copy_id": copy.get("copy_id"),
                        "copy_pk": copy.get("id"),
                        "receiver": p,
                        "experiment_code": exp_code,
                        "chapter_keys": [x.get("chapter_key") for x in copy_conflicts],
                        "conflicts": copy_conflicts,
                        "status": "待处理",
                        "created_at": now_iso(),
                    }
                    store.rows("revocation_conflicts").append(conflict_row)
                    copy["conflict_id"] = conflict_row["conflict_id"]
                    conflicts.append(self.copy_summary(copy, include_chapters=True))

        return {
            "ok": True,
            "message": f"已撤回 {len(targets)} 项授权，发现 {len(conflicts)} 笔待处理副本冲突",
            "revoked_grants": [dict(g) for g in targets],
            "grants": [dict(g) for g in targets],
            "conflicts": conflicts,
            "pending_copies": conflicts,
        }

    revoke_grant = revoke_chapter_grant
    revoke_permission = revoke_chapter_grant
    revoke_chapter_permission = revoke_chapter_grant
    withdraw_grant = revoke_chapter_grant

    # ---------- 预览与受控副本 ----------

    def _normalize_recipients(self, recipients: Any) -> list[dict[str, Any]]:
        if recipients is None:
            return []
        if isinstance(recipients, dict):
            normalized = []
            for principal, scopes in recipients.items():
                if isinstance(scopes, dict) and not any(k in scopes for k in ("grants", "scopes", "permissions", "chapters")):
                    # 形如 {甲: {EXP-A: ["public"]}} 的实验维度授权映射。
                    normalized.append({"principal": principal, "grants": scopes})
                else:
                    normalized.append({"principal": principal, "grants": scopes})
            recipients = normalized
        if isinstance(recipients, str):
            recipients = [x.strip() for x in recipients.replace("，", ",").split(",") if x.strip()]
        result = []
        for item in recipients:
            if isinstance(item, str):
                result.append({"principal": item, "receiver": item, "接收方": item})
            elif isinstance(item, dict):
                p = item.get("principal") or item.get("receiver") or item.get("接收方") or item.get("name")
                row = copy.deepcopy(item)
                row["principal"] = p
                row["receiver"] = p
                row["接收方"] = p
                result.append(row)
        return result

    def _filter_version_chapters(self, chapters: list[dict[str, Any]], requested: Any) -> list[dict[str, Any]]:
        if requested is None:
            return list(chapters)
        if isinstance(requested, str):
            requested = [x.strip() for x in requested.replace("，", ",").split(",") if x.strip()]
        result: list[dict[str, Any]] = []
        for selector in requested or []:
            if self.canonical_chapter_key(selector) == "metric":
                matches = [c for c in chapters if self._chapter_matches(c, "metric")]
            else:
                matches = [c for c in chapters if self._chapter_matches(c, selector)]
            if matches:
                for ch in matches:
                    if not any(c.get("chapter_key") == ch.get("chapter_key") for c in result):
                        result.append(ch)
            else:
                key = self.canonical_chapter_key(selector)
                result.append({
                    "chapter_key": key,
                    "canonical_key": key,
                    "chapter_name": selector if isinstance(selector, str) else self._chapter_selector(selector),
                    "experiment_code": (chapters[0] if chapters else {}).get("experiment_code", ""),
                    "report_version": (chapters[0] if chapters else {}).get("report_version"),
                    "public": key == "significance",
                    "required_permission": "attribution:detail" if key == "attribution" else "report:read",
                    "not_in_version": True,
                })
        return result

    def preview_distribution(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        data = self._payload(args, kwargs, ("_report", "recipients", "_third", "_fourth"))
        third = data.pop("_third", None)
        fourth = data.pop("_fourth", None)
        if isinstance(third, (list, dict)):
            data.setdefault("grants", third)
        elif third is not None:
            data.setdefault("version", third)
        if isinstance(fourth, (list, dict)):
            data.setdefault("grants", fourth)
        elif fourth is not None:
            data.setdefault("version", fourth)
        report = self.resolve_report(args[0] if args else None, **data)
        if report is None:
            return {"ok": False, "message": "报告不存在", "previews": []}
        version_ref = self._first(data, "version", "report_version", "报告版次", "版次")
        version = self.get_version(report, version_ref)
        if version is None:
            # 派送前预览允许先按当前章节选择构造不落库快照。
            built = self.build_version(report, persist=False, version=version_ref,
                                       selected_chapters=self._first(data, "chapters", "selected_chapters", "章节选择"))
            if not built.get("ok"):
                return built
            version = built["version"]
        recipients = self._normalize_recipients(self._first(
            data, "recipients", "receivers", "接收方", "recipient",
            "receiver_scopes", "recipient_scopes", "principal_scopes",
            "recipient_permissions", "receiver_permissions",
        ))
        global_grants = self._normalize_extra_grants(
            data.get("grants") or data.get("chapter_grants") or data.get("permissions")
            or data.get("principal_grants") or data.get("authorization_scopes")
            or data.get("receiver_grants") or data.get("recipient_grants"),
            default_exp=version.get("experiment_code"),
        )
        previews = []
        requested_all = self._first(data, "chapters", "selected_chapters", "chapter_keys", "章节选择")
        for recipient in recipients:
            p = norm_text(recipient.get("principal"))
            requested = (
                recipient.get("selected_chapters")
                or recipient.get("requested_chapters")
                or recipient.get("chapters")
                or requested_all
            )
            candidate_chapters = self._filter_version_chapters(version.get("chapters", []), requested)
            recipient_grants = self._normalize_extra_grants(
                recipient.get("grants") or recipient.get("chapter_grants") or recipient.get("permissions")
                or recipient.get("scopes") or recipient.get("authorized_chapters")
                or recipient.get("allowed_chapters"),
                default_principal=p,
                default_exp=version.get("experiment_code"),
            )
            auth = self.authorize_chapters(
                p,
                version.get("experiment_code"),
                candidate_chapters,
                extra_grants=global_grants + recipient_grants,
                allow_public=bool(data.get("allow_public", True)),
            )
            previews.append({
                "receiver": p,
                "principal": p,
                "接收方": p,
                "report_code": version.get("report_code"),
                "report_version": version.get("report_version"),
                "实验编码": version.get("experiment_code"),
                "chapters": auth["allowed"],
                "allowed_chapters": auth["allowed"],
                "granted_chapters": auth["allowed"],
                "chapter_keys": [c.get("chapter_key") for c in auth["allowed"]],
                "chapter_names": [c.get("chapter_name") for c in auth["allowed"]],
                "metric_chapters": [self._chapter_manifest_item(c) for c in auth["allowed"]
                                    if self.canonical_chapter_key(c.get("chapter_key")) == "metric"
                                    or str(c.get("chapter_key", "")).startswith("metric:")
                                    or c.get("metric_codes")],
                "metric_codes": sorted({code for c in auth["allowed"] for code in (c.get("metric_codes") or [])}),
                "excluded_chapters": auth["excluded"],
                "denied_chapters": auth["excluded"],
                "rejected_chapters": auth["excluded"],
                "missing_chapters": auth["excluded"],
                "can_receive": bool(auth["allowed"]),
            })
        return {
            "ok": True,
            "message": "已生成按接收方章节预览",
            "report_code": version.get("report_code"),
            "report_version": version.get("report_version"),
            "version": version,
            "previews": previews,
            "items": previews,
        }

    preview_recipients = preview_distribution
    preview_recipient_chapters = preview_distribution
    preview_dispatch = preview_distribution
    preview_recipient_scope = preview_distribution
    preview_scopes = preview_distribution
    preview_recipient_distribution = preview_distribution

    def _chapter_manifest_item(self, chapter: dict[str, Any]) -> dict[str, Any]:
        return {
            "chapter_key": chapter.get("chapter_key"),
            "canonical_key": chapter.get("canonical_key"),
            "chapter_code": chapter.get("chapter_code"),
            "chapter_name": chapter.get("chapter_name"),
            "experiment_code": chapter.get("experiment_code"),
            "report_version": chapter.get("report_version"),
            "metric_codes": chapter.get("metric_codes") or [],
            "digest": chapter.get("digest"),
        }

    def dispatch_report(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        data = self._payload(args, kwargs, ("_report", "recipients", "_third", "_fourth"))
        third = data.pop("_third", None)
        fourth = data.pop("_fourth", None)
        if isinstance(third, (list, dict)):
            data.setdefault("grants", third)
        elif third is not None:
            data.setdefault("version", third)
        if isinstance(fourth, (list, dict)):
            data.setdefault("grants", fourth)
        report = self.resolve_report(args[0] if args and not isinstance(args[0], (list, dict)) else None, **data)
        if report is None and args and isinstance(args[0], dict) and "values" not in args[0]:
            report = self.resolve_report(args[0])
        if report is None:
            return {"ok": False, "message": "报告不存在"}

        version_ref = self._first(data, "version", "report_version", "报告版次", "版次")
        version = self.get_version(report, version_ref)
        if version is None:
            built = self.build_version(
                report,
                version=version_ref,
                selected_chapters=self._first(data, "chapters", "selected_chapters", "章节选择"),
                supplied_chapters=self._first(data, "chapter_definitions"),
            )
            if not built.get("ok"):
                return built
            version = built["version"]

        recipients = self._normalize_recipients(self._first(
            data, "recipients", "receivers", "接收方", "recipient",
            "receiver_scopes", "recipient_scopes", "principal_scopes",
            "recipient_permissions", "receiver_permissions",
        ))
        if not recipients:
            return {"ok": False, "message": "缺少接收方列表"}
        extra_grants = data.get("grants") or data.get("chapter_grants") or data.get("permissions")
        if isinstance(extra_grants, dict):
            extra_grants = [extra_grants]
        strict = bool(self._first(data, "strict", "strict_scope", default=False))
        distributor = self._first(data, "distributor", "分发员", "operator", default="系统分发员")
        channel_default = self._first(data, "channel", "分发渠道", default="站内信")
        batch_id = self._first(data, "batch_id", "分发批次", default=f"RD-{datetime.now().strftime('%Y%m%d%H%M%S%f')}")

        previews = self.preview_distribution(
            report,
            version=version.get("report_version"),
            recipients=recipients,
            grants=extra_grants,
        )["previews"]
        if strict and any(p["excluded_chapters"] for p in previews):
            return {"ok": False, "message": "存在未授权章节，严格模式下未创建派送副本", "previews": previews}

        copies: list[dict[str, Any]] = []
        denied: list[dict[str, Any]] = []
        for recipient, preview in zip(recipients, previews):
            p = preview["receiver"]
            if not preview["chapters"]:
                denied.append(preview)
                continue
            row_id = next_id("report_dist")
            copy_id = f"CP-{row_id:04d}"
            order_no = f"PD-{row_id:04d}"
            ts = now_iso()
            details = []
            for ch in preview["chapters"]:
                details.append({
                    "id": next_id("report_delivery_details"),
                    "copy_id": copy_id,
                    "派送单号": order_no,
                    "report_code": version.get("report_code"),
                    "report_version": version.get("report_version"),
                    "experiment_code": version.get("experiment_code"),
                    "receiver": p,
                    "chapter_key": ch.get("chapter_key"),
                    "chapter_code": ch.get("chapter_code"),
                    "chapter_name": ch.get("chapter_name"),
                    "metric_codes": ch.get("metric_codes") or [],
                    "digest": ch.get("digest"),
                    "status": "受控副本已生成",
                    "delivered_at": ts,
                    "basis": ch.get("authorization_basis"),
                })
                store.rows("report_delivery_details").append(details[-1])
            row = {
                "id": row_id,
                "type": "controlled_report_copy",
                "受控副本": True,
                "copy_id": copy_id,
                "副本编号": copy_id,
                "派送单号": order_no,
                "dispatch_id": order_no,
                "order_id": order_no,
                "分发批次": batch_id,
                "batch_id": batch_id,
                "报告编码": version.get("report_code"),
                "report_code": version.get("report_code"),
                "报告版次": version.get("report_version"),
                "report_version": version.get("report_version"),
                "version": version.get("report_version"),
                "版次": version.get("report_version"),
                "实验编码": version.get("experiment_code"),
                "experiment_code": version.get("experiment_code"),
                "实验归属": (
                    report.get("实验归属") or report.get("实验负责人") or report.get("负责人")
                    or report.get("owner") or report.get("owner_name") or version.get("experiment_code")
                ),
                "experiment_owner": (
                    report.get("实验归属") or report.get("实验负责人") or report.get("负责人")
                    or report.get("owner") or report.get("owner_name") or ""
                ),
                "接收方": p,
                "receiver": p,
                "principal": p,
                "分发渠道": recipient.get("channel") or recipient.get("分发渠道") or channel_default,
                "channel": recipient.get("channel") or recipient.get("分发渠道") or channel_default,
                "distributor": distributor,
                "分发员": distributor,
                "status": "排队中",
                "送达状态": "排队中",
                "pending": True,
                "abnormal": False,
                "created_at": ts,
                "queued_at": ts,
                "left_dispatch_queue": False,
                "left_queue": False,
                "handed_to_channel": False,
                "chapters": preview["chapters"],
                "allowed_chapters": preview["chapters"],
                "granted_chapters": preview["chapters"],
                "actual_chapters": preview["chapters"],
                "delivered_chapters": preview["chapter_keys"],
                "delivered_chapter_keys": preview["chapter_keys"],
                "chapter_manifest": [self._chapter_manifest_item(c) for c in preview["chapters"]],
                "chapter_keys": preview["chapter_keys"],
                "chapter_names": preview["chapter_names"],
                "实际交付章节": preview["chapter_names"],
                "实际指标章节": preview["metric_chapters"],
                "excluded_chapters": preview["excluded_chapters"],
                "denied_chapters": preview["excluded_chapters"],
                "rejected_chapters": preview["excluded_chapters"],
                "authorization_snapshot": [
                    {"chapter_key": c.get("chapter_key"), "basis": c.get("authorization_basis")}
                    for c in preview["chapters"]
                ],
                "delivery_details": details,
                "delivery_items": details,
                "交付明细": details,
                "metric_chapters": preview["metric_chapters"],
                "metric_codes": preview["metric_codes"],
                "events": [{"at": ts, "event": "CREATE_CONTROLLED_COPY", "message": "按当前实验授权生成受控派送副本"}],
                "receipt": None,
            }
            store.rows("report_dist").append(row)
            copies.append(row)

        ok = bool(copies)
        all_details = [detail for copy in copies for detail in (copy.get("delivery_details") or [])]
        return {
            "ok": ok,
            "message": f"已生成 {len(copies)} 份受控副本，{len(denied)} 个接收方无可用章节" if ok else "所有接收方均未获得可交付章节",
            "batch_id": batch_id,
            "分发批次": batch_id,
            "copies": copies,
            "items": copies,
            "results": copies,
            "delivery_details": all_details,
            "交付明细": all_details,
            "entry": copies[0] if len(copies) == 1 else None,
            "denied": denied,
            "rejected_recipients": denied,
            "previews": previews,
        }

    create_distribution = dispatch_report
    create_controlled_copies = dispatch_report
    create_controlled_dispatch = dispatch_report
    distribute_to_recipients = dispatch_report
    distribute_to_receivers = dispatch_report
    dispatch_to_recipients = dispatch_report
    distribute_report = dispatch_report
    send_report = dispatch_report

    def list_copies(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        data = self._payload(args, kwargs)
        report_code = self._first(data, "report_code", "报告编码")
        receiver = self._first(data, "receiver", "principal", "接收方")
        batch_id = self._first(data, "batch_id", "分发批次")
        status = self._first(data, "status", "状态")
        pending_only = bool(self._first(data, "pending_only", "in_queue", "未离开队列", default=False))
        copies = [r for r in store.rows("report_dist") if r.get("受控副本") or r.get("copy_id")]
        if report_code:
            copies = [c for c in copies if norm_text(c.get("报告编码")) == norm_text(report_code)]
        if receiver:
            copies = [c for c in copies if self._grant_principal(c) == norm_text(receiver) or norm_text(c.get("接收方")) == norm_text(receiver)]
        if batch_id:
            copies = [c for c in copies if norm_text(c.get("分发批次")) == norm_text(batch_id)]
        if status:
            copies = [c for c in copies if norm_text(c.get("status")) == norm_text(status)
                      or norm_text(c.get("送达状态")) == norm_text(status)]
        if pending_only:
            copies = [c for c in copies if c.get("status") in ACTIVE_COPY_STATUSES and not c.get("left_dispatch_queue")]
        return copies

    def list_pending_copies(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        kwargs["pending_only"] = True
        return self.list_copies(*args, **kwargs)

    def list_conflicts(self, status: str | None = None, **kwargs: Any) -> list[dict[str, Any]]:
        rows = list(store.rows("revocation_conflicts"))
        if status:
            rows = [r for r in rows if r.get("status") == status]
        return rows

    list_queue = list_pending_copies

    def get_copy(self, ref: Any = None, **kwargs: Any) -> dict[str, Any] | None:
        if isinstance(ref, dict):
            return ref
        copy_id = self._first(kwargs, "copy_id", "id", "entry_id")
        if ref is not None and copy_id is None:
            copy_id = ref
        if isinstance(copy_id, int) or (isinstance(copy_id, str) and copy_id.isdigit()):
            row = store.find("report_dist", int(copy_id))
            if row is not None:
                return row
        text = norm_text(copy_id)
        return next((c for c in self.list_copies()
                     if text in {norm_text(c.get("copy_id")), norm_text(c.get("派送单号")),
                                 norm_text(c.get("dispatch_id")), norm_text(c.get("id"))}), None)

    def copy_summary(self, ref: Any, include_chapters: bool = False) -> dict[str, Any] | None:
        copy = self.get_copy(ref) if not isinstance(ref, dict) else ref
        if copy is None:
            return None
        data = {
            "id": copy.get("id"),
            "copy_id": copy.get("copy_id"),
            "派送单号": copy.get("派送单号"),
            "分发批次": copy.get("分发批次"),
            "report_code": copy.get("报告编码"),
            "report_version": copy.get("report_version"),
            "experiment_code": copy.get("实验编码"),
            "receiver": copy.get("接收方"),
            "status": copy.get("status"),
            "claimed_by": copy.get("claimed_by"),
            "claimed_at": copy.get("claimed_at"),
            "sent_at": copy.get("sent_at"),
            "signed_at": copy.get("signed_at"),
            "chapter_keys": copy.get("chapter_keys"),
            "chapter_names": copy.get("chapter_names"),
            "excluded_chapters": copy.get("excluded_chapters"),
            "metric_codes": copy.get("metric_codes"),
            "authorization_conflict": copy.get("authorization_conflict"),
            "conflict_status": copy.get("conflict_status"),
        }
        if include_chapters:
            data["chapters"] = copy.get("chapter_manifest") or copy.get("chapters")
            data["authorization_snapshot"] = copy.get("authorization_snapshot")
            data["delivery_details"] = copy.get("delivery_details")
        return data

    def audit_copy(self, ref: Any = None, **kwargs: Any) -> dict[str, Any]:
        copy = self.get_copy(ref, **kwargs)
        if copy is None:
            return {"ok": False, "message": "受控副本不存在"}
        conflicts = self.copy_conflicts(copy)
        receipt = copy.get("receipt")
        receipt_check = self.verify_receipt(receipt_no=(receipt or {}).get("receipt_no")) if receipt else {"valid": False}
        return {
            "ok": True,
            "copy": copy,
            "entry": copy,
            "summary": self.copy_summary(copy, include_chapters=True),
            "delivery_details": copy.get("delivery_details") or [],
            "delivery_items": copy.get("delivery_items") or copy.get("delivery_details") or [],
            "交付明细": copy.get("交付明细") or copy.get("delivery_details") or [],
            "conflicts": conflicts,
            "current_grant_conflicts": conflicts,
            "receipt": receipt,
            "receipt_check": receipt_check,
        }

    track_copy = audit_copy
    trace_copy = audit_copy
    get_delivery = audit_copy

    def get_delivery_details(self, ref: Any = None, **kwargs: Any) -> dict[str, Any]:
        result = self.audit_copy(ref, **kwargs)
        if not result.get("ok"):
            return result
        return {"ok": True, "copy_id": result["copy"].get("copy_id"), "delivery_details": result["delivery_details"]}

    def list_delivery_details(self, ref: Any = None, **kwargs: Any) -> list[dict[str, Any]]:
        if ref is None:
            return list(store.rows("report_delivery_details"))
        return (self.get_delivery_details(ref, **kwargs).get("delivery_details") or [])

    def open_copy(self, ref: Any = None, principal: Any = None, receiver: Any = None,
                  role: str = "", **kwargs: Any) -> dict[str, Any]:
        copy = self.get_copy(ref, **kwargs)
        if copy is None:
            return {"ok": False, "status_code": 404, "message": "受控副本不存在"}
        viewer = norm_text(principal or receiver or self._first(kwargs, "user", "接收方"))
        is_distributor = role in {"distributor", "分发员", "auditor", "审计"} or kwargs.get("allow_distributor")
        if viewer and viewer != norm_text(copy.get("接收方")) and not is_distributor:
            return {"ok": False, "status_code": 403, "message": "无权打开该受控派送副本", "chapters": []}
        if copy.get("status") in {"已作废", "已拦截", "已收回", "已取消"} and not is_distributor:
            return {"ok": False, "status_code": 403, "message": "该副本已在离开分发队列前收回", "chapters": []}
        return {
            "ok": True,
            "copy_id": copy.get("copy_id"),
            "report_code": copy.get("报告编码"),
            "report_version": copy.get("report_version"),
            "experiment_code": copy.get("实验编码"),
            "receiver": copy.get("接收方"),
            "status": copy.get("status"),
            "chapters": copy.get("chapters") or [],
            "chapter_keys": copy.get("chapter_keys"),
            "message": "仅返回本次派送许可且已快照的章节",
        }

    # ---------- 领取、冲突、发送、签收 ----------

    def open_distribution(self, ref: Any = None, principal: Any = None, **kwargs: Any) -> dict[str, Any]:
        return self.open_copy(ref, principal=principal, **kwargs)

    def _add_event(self, copy: dict[str, Any], event: str, message: str, extra: dict[str, Any] | None = None) -> None:
        item = {"at": now_iso(), "event": event, "message": message}
        if extra:
            item.update(extra)
        copy.setdefault("events", []).append(item)

    def _resolve_conflict_rows(self, copy: dict[str, Any], resolution: str) -> None:
        for row in store.rows("revocation_conflicts"):
            if str(row.get("copy_pk")) == str(copy.get("id")) and row.get("status") == "待处理":
                row["status"] = "已处理"
                row["resolution"] = resolution
                row["resolved_at"] = now_iso()

    def claim_copy(self, ref: Any = None, distributor: Any = None, operator: Any = None, **kwargs: Any) -> dict[str, Any]:
        copy = self.get_copy(ref, **kwargs)
        if copy is None:
            return {"ok": False, "message": "受控副本不存在"}
        who = norm_text(distributor or operator or self._first(kwargs, "claimed_by", "分发员", default="分发员"))
        if copy.get("status") == "已领取":
            return {"ok": True, "message": "副本已被领取", "copy": copy, "entry": copy}
        if copy.get("status") not in ACTIVE_COPY_STATUSES:
            return {"ok": False, "message": f"当前状态 {copy.get('status')} 不可领取", "copy": copy}
        ts = now_iso()
        copy["status"] = "已领取"
        copy["送达状态"] = "待发送"
        copy["队列状态"] = "待发送"
        copy["pending"] = True
        copy["claimed_by"] = who
        copy["distributor"] = who
        copy["分发员"] = who
        copy["claimed_at"] = ts
        copy["left_dispatch_queue"] = False
        copy["left_queue"] = False
        copy["handed_to_channel"] = False
        self._add_event(copy, "CLAIMED", "分发员已领走，尚未交给渠道", {"distributor": who})
        for detail in copy.get("delivery_details", []):
            detail["status"] = "已领取待发送"
            detail["claimed_at"] = ts
        return {"ok": True, "message": "副本已领取并冻结待发送状态", "copy": copy, "entry": copy}

    checkout_copy = claim_copy
    pickup_copy = claim_copy
    claim_distribution = claim_copy
    checkout_distribution = claim_copy

    def copy_conflicts(self, ref: Any = None, **kwargs: Any) -> list[dict[str, Any]]:
        copy = self.get_copy(ref, **kwargs)
        if copy is None:
            return []
        conflicts = []
        grants = {str(g.get("grant_id") or g.get("id")): g for g in self._grant_rows()}
        for auth in copy.get("authorization_snapshot", []):
            for basis in auth.get("basis") or []:
                gid = norm_text(basis.get("grant_id"))
                if not gid or gid == "BUILTIN-PUBLIC":
                    continue
                grant = grants.get(gid)
                if grant is not None and not self._grant_active(grant):
                    claimed_at = copy.get("claimed_at") or copy.get("领取时间") or copy.get("claimedAt")
                    revoked_at = grant.get("revoked_at") or grant.get("撤回时间") or grant.get("revokedAt")
                    conflicts.append({
                        "copy_id": copy.get("copy_id"),
                        "chapter_key": auth.get("chapter_key"),
                        "grant_id": gid,
                        "status": grant.get("status"),
                        "revoked_at": revoked_at,
                        "claimed_at": claimed_at,
                        "claimed_before_revocation": bool(claimed_at and revoked_at and claimed_at <= revoked_at),
                        "frozen_snapshot_honored": True,
                        "message": "章节授权在副本生成后被撤回",
                    })
        return conflicts

    def send_copy(self, ref: Any = None, channel: Any = None, allow_revoked: bool = False,
                  override: bool = False, conflict_resolution: str = "", decision: str = "", **kwargs: Any) -> dict[str, Any]:
        copy = self.get_copy(ref, **kwargs)
        if copy is None:
            return {"ok": False, "message": "受控副本不存在"}
        if copy.get("status") in {"已送达", "已签收", "已确认"}:
            return {"ok": True, "idempotent": True, "message": "副本已离开分发队列并送达", "copy": copy, "entry": copy}
        if copy.get("status") in {"已作废", "已拦截", "已收回", "已取消"}:
            return {"ok": False, "message": "副本已收回，不能发送；请重新发起派送单", "copy": copy}

        conflicts = self.copy_conflicts(copy)
        strict_current_grant = bool(kwargs.get("strict_current_grant") or kwargs.get("check_current_grants"))
        grandfathered_claim = any(c.get("claimed_before_revocation") for c in conflicts)
        if conflicts and strict_current_grant and not (allow_revoked or override):
            copy["authorization_conflict"] = True
            copy["conflict_status"] = "撤回冲突待处理"
            self._add_event(copy, "REVOCATION_CONFLICT", "严格模式：发送前发现授权撤回冲突")
            return {
                "ok": False,
                "status_code": 409,
                "code": "REVOCATION_CONFLICT",
                "message": "章节授权已撤回，旧副本存在待处理冲突；请放行撤回前已领取的副本或收回后重新发起派送",
                "copy": copy,
                "entry": copy,
                "conflicts": conflicts,
                "options": ["honor_pre_revocation_claim", "withhold_and_reissue"],
            }
        if conflicts and not (allow_revoked or override or grandfathered_claim):
            copy["authorization_conflict"] = True
            copy["conflict_status"] = "撤回冲突待处理"
            self._add_event(copy, "REVOCATION_CONFLICT", "发送前发现授权撤回冲突")
            return {
                "ok": False,
                "status_code": 409,
                "code": "REVOCATION_CONFLICT",
                "message": "章节授权已撤回，且无法证明副本在撤回前已领取；请收回后重新发起派送",
                "copy": copy,
                "entry": copy,
                "conflicts": conflicts,
                "options": ["honor_pre_revocation_claim", "withhold_and_reissue"],
            }

        ts = now_iso()
        use_channel = channel or copy.get("分发渠道") or copy.get("channel") or "站内信"
        copy["status"] = "已送达"
        copy["送达状态"] = "已送达"
        copy["分发渠道"] = use_channel
        copy["channel"] = use_channel
        copy["pending"] = False
        copy["abnormal"] = False
        copy["sent_at"] = ts
        copy["delivered_at"] = ts
        copy["left_dispatch_queue"] = True
        copy["left_queue"] = True
        copy["handed_to_channel"] = True
        copy["authorization_conflict"] = bool(conflicts)
        if conflicts:
            copy["conflict_status"] = conflict_resolution or decision or "pre_revocation_claim_honored"
            copy["conflict_resolved_at"] = ts
            copy["conflict_resolution"] = copy["conflict_status"]
        self._add_event(copy, "SENT", f"已通过 {use_channel} 交给渠道",
                        {"conflicts": conflicts, "resolution": copy.get("conflict_resolution")})
        self._resolve_conflict_rows(copy, copy.get("conflict_resolution") or "sent")
        for detail in copy.get("delivery_details", []):
            detail["status"] = "已送达"
            detail["sent_at"] = ts
            detail["channel"] = use_channel

        report = self.resolve_report(copy.get("报告编码"))
        if report is not None:
            report["分发回执"] = f"受控副本 {copy.get('copy_id')} 已送达:{use_channel}"
        return {"ok": True, "message": f"副本 {copy.get('copy_id')} 已通过 {use_channel} 送达", "copy": copy, "entry": copy}

    deliver_copy = send_copy
    dispatch_controlled_copy = send_copy
    deliver_to_channel = send_copy
    hand_to_channel = send_copy
    mark_sent = send_copy

    def withhold_copy(self, ref: Any = None, reason: str = "", action: str = "收回", **kwargs: Any) -> dict[str, Any]:
        copy = self.get_copy(ref, **kwargs)
        if copy is None:
            return {"ok": False, "message": "受控副本不存在"}
        if copy.get("status") in {"已送达", "已签收", "已确认"}:
            return {"ok": False, "message": "已离开队列并签收的副本不能静默改写或收回", "copy": copy}
        ts = now_iso()
        status = {"拦截": "已拦截", "作废": "已作废", "取消": "已取消"}.get(action, "已收回")
        copy["status"] = status
        copy["送达状态"] = status
        copy["pending"] = False
        copy["abnormal"] = True
        copy["withheld_at"] = ts
        copy["withhold_reason"] = reason or "授权撤回，副本在离开分发队列前收回"
        copy["left_dispatch_queue"] = True
        copy["left_queue"] = True
        copy["handed_to_channel"] = False
        copy["conflict_status"] = "withheld_before_channel"
        self._add_event(copy, "WITHHELD", copy["withhold_reason"])
        self._resolve_conflict_rows(copy, action or "withheld")
        return {"ok": True, "message": f"旧副本已{status}，章节快照和授权依据保留可查", "copy": copy, "entry": copy}

    cancel_copy = withhold_copy
    recall_copy = withhold_copy
    block_copy = withhold_copy

    def process_pending_copy(self, ref: Any = None, decision: Any = None, action: Any = None,
                             resolution: Any = None, **kwargs: Any) -> dict[str, Any]:
        """办理撤回冲突。

        显式 decision 支持 send/honor/放行/继续 或 withhold/recall/收回/作废。
        未显式选择时，若副本确为撤回前领取，则按“旧授权快照一次性放行”办理；
        否则要求先明确处理方式。
        """
        copy = self.get_copy(ref, **kwargs)
        if copy is None:
            return {"ok": False, "message": "受控副本不存在"}
        choice = norm_text(decision or action or resolution or self._first(kwargs, "处理决定", "处理方式"))
        send_words = {"send", "deliver", "continue", "honor", "release", "放行", "继续", "发送", "送达", "办理", "继续派送", "按原授权送达"}
        withhold_words = {"withhold", "recall", "cancel", "block", "reject", "收回", "撤回", "作废", "拦截", "取消", "不予发送"}
        if choice.lower() in {x.lower() for x in send_words} or choice in send_words:
            return self.send_copy(copy, allow_revoked=True, conflict_resolution=choice or "honor_pre_revocation_claim")
        if choice.lower() in {x.lower() for x in withhold_words} or choice in withhold_words:
            return self.withhold_copy(copy, action=choice or "收回", **kwargs)

        conflicts = self.copy_conflicts(copy)
        can_grandfather = any(c.get("claimed_before_revocation") for c in conflicts)
        if not conflicts:
            return self.send_copy(copy)
        if can_grandfather:
            return self.send_copy(copy, allow_revoked=True, conflict_resolution="pre_revocation_claim_honored")
        return {
            "ok": False,
            "code": "DECISION_REQUIRED",
            "message": "该副本不是在撤回前领取，不能按旧授权放行；请收回或重新发起派送",
            "copy": copy,
            "conflicts": conflicts,
            "options": ["withhold_and_reissue"],
        }

    handle_conflict = process_pending_copy
    resolve_conflict = process_pending_copy
    resolve_pending_copy = process_pending_copy
    process_pending_dispatch = process_pending_copy
    handle_pending_dispatch = process_pending_copy
    resolve_revocation_conflict = process_pending_copy
    handle_revocation_conflict = process_pending_copy
    handle_pending_revocation = process_pending_copy
    settle_pending_copy = process_pending_copy

    # ---------- 签收与核对 ----------

    def confirm_receipt(self, ref: Any = None, receiver: Any = None, principal: Any = None,
                        signature: Any = None, signed_at: Any = None, **kwargs: Any) -> dict[str, Any]:
        copy = self.get_copy(ref, **kwargs)
        if copy is None:
            return {"ok": False, "message": "受控副本不存在"}
        signer = norm_text(receiver or principal or self._first(kwargs, "received_by", "signed_by", "签收人", "接收方"))
        if signer and signer != norm_text(copy.get("接收方")):
            return {"ok": False, "status_code": 403, "message": "只有该副本的指定接收方可以签收", "copy": copy}
        if copy.get("status") in {"已作废", "已拦截", "已收回", "已取消"}:
            return {"ok": False, "message": "副本已收回，不能签收", "copy": copy}
        if copy.get("status") in {"排队中", "待领取", "已领取", "待发送"}:
            sent = self.send_copy(copy)
            if not sent.get("ok"):
                return sent

        ts = signed_at or now_iso()
        receipt_id = next_id("report_receipts")
        receipt_no = f"RCPT-{copy.get('id'):04d}-{receipt_id}"
        manifest = copy.get("chapter_manifest") or [self._chapter_manifest_item(c) for c in copy.get("chapters", [])]
        metric_chapters = [m for m in manifest
                           if m.get("canonical_key") == "metric" or str(m.get("chapter_key", "")).startswith("metric:")
                           or m.get("metric_codes")]
        receipt = {
            "id": receipt_id,
            "receipt_no": receipt_no,
            "copy_id": copy.get("copy_id"),
            "派送单号": copy.get("派送单号"),
            "dispatch_id": copy.get("dispatch_id"),
            "batch_id": copy.get("分发批次"),
            "分发批次": copy.get("分发批次"),
            "report_code": copy.get("报告编码"),
            "报告编码": copy.get("报告编码"),
            "report_version": copy.get("report_version"),
            "报告版次": copy.get("报告版次"),
            "experiment_code": copy.get("实验编码"),
            "实验编码": copy.get("实验编码"),
            "receiver": copy.get("接收方"),
            "接收方": copy.get("接收方"),
            "signed_by": signer or copy.get("接收方"),
            "签收人": signer or copy.get("接收方"),
            "signed_at": ts,
            "签收时间": ts,
            "signature": norm_text(signature) or digest_object({"copy": copy.get("copy_id"), "manifest": manifest, "at": ts}),
            "chapter_manifest": copy.deepcopy(manifest) if False else copy_deep(manifest),
            "chapters": copy_deep(copy.get("chapters") or []),
            "chapter_keys": list(copy.get("chapter_keys") or []),
            "delivered_chapters": list(copy.get("chapter_keys") or []),
            "actual_chapter_keys": list(copy.get("chapter_keys") or []),
            "chapter_names": list(copy.get("chapter_names") or []),
            "实际交付章节": list(copy.get("chapter_names") or []),
            "实际指标章节": copy_deep(metric_chapters),
            "metric_chapters": copy_deep(metric_chapters),
            "metric_codes": list(copy.get("metric_codes") or sorted({code for m in metric_chapters for code in m.get("metric_codes", [])})),
            "authorization_snapshot": copy_deep(copy.get("authorization_snapshot") or []),
            "scope_fingerprint": digest_object(sorted(copy.get("chapter_keys") or [])),
            "version_digest": digest_object(manifest),
            "valid": True,
        }
        store.rows("report_receipts").append(receipt)
        copy["status"] = "已签收"
        copy["送达状态"] = "已签收"
        copy["签收状态"] = "已签收"
        copy["确认状态"] = "已确认"
        copy["pending"] = False
        copy["signed_at"] = ts
        copy["签收时间"] = ts
        copy["receipt_no"] = receipt_no
        copy["receipt"] = copy_deep(receipt)
        self._add_event(copy, "RECEIPT_CONFIRMED", "接收方逐人确认签收", {"receipt_no": receipt_no})
        for detail in copy.get("delivery_details", []):
            detail["status"] = "已签收"
            detail["signed_at"] = ts
        return {"ok": True, "message": "签收成功，真实回执已独立留存", "receipt": receipt, "entry": copy, "copy": copy}

    sign_receipt = confirm_receipt
    acknowledge_copy = confirm_receipt
    acknowledge_receipt = confirm_receipt
    confirm_delivery = confirm_receipt

    def _scope_keys_from_query(self, data: dict[str, Any]) -> list[str] | None:
        raw = self._first(data, "chapter_keys", "chapters", "chapter_codes", "granted_chapters", "章节授权", "授权章节")
        if raw is None:
            return None
        if isinstance(raw, str):
            raw = [x.strip() for x in raw.replace("，", ",").split(",") if x.strip()]
        keys = []
        for item in raw or []:
            if isinstance(item, dict):
                keys.append(norm_text(item.get("chapter_key") or item.get("key") or item.get("chapter_name")))
            else:
                keys.append(norm_text(item))
        return sorted(self.canonical_chapter_key(k) for k in keys if k)

    def verify_receipt(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        data = self._payload(args, kwargs, ("report_code", "version", "receiver", "chapters"))
        # 兼容 (report, receiver, version, chapters) 与 (report, receiver, chapters) 两种常见位置参数顺序。
        positional = list(args[1:])
        if positional and not isinstance(args[0], dict):
            lists = [x for x in positional if isinstance(x, (list, tuple, set))]
            versions = [x for x in positional if isinstance(x, int) or (isinstance(x, str) and norm_version(x) != x)]
            scalars = [x for x in positional if isinstance(x, str)]
            if lists:
                data["chapters"] = lists[0]
            if versions:
                data["version"] = versions[0]
            people = [x for x in scalars if x != data.get("version")]
            if people and "receiver" not in kwargs:
                # 第一个非版次字符串通常是接收方；若调用形如 (report, version, receiver)，也能取回 receiver。
                data["receiver"] = people[-1] if versions and len(people) > 1 else people[0]
        if args and isinstance(args[0], str) and args[0].startswith("RCPT"):
            data["receipt_no"] = args[0]
            data.pop("report_code", None)
        elif args and isinstance(args[0], int):
            data["copy_id"] = args[0]
            data.pop("report_code", None)
        receipt_no = self._first(data, "receipt_no", "回执编号", "签收编号")
        copy_ref = self._first(data, "copy_id", "copy_ref", "id", "entry_id")
        report_code = self._first(data, "report_code", "报告编码")
        version = norm_version(self._first(data, "version", "report_version", "报告版次", "版次"))
        receiver = self._first(data, "receiver", "principal", "接收方")
        scope_keys = self._scope_keys_from_query(data)
        grant_ids = data.get("grant_ids") or data.get("authorization_grant_ids")

        receipts = list(store.rows("report_receipts"))
        if receipt_no:
            receipts = [r for r in receipts if norm_text(r.get("receipt_no")) == norm_text(receipt_no)]
        if copy_ref is not None:
            copy = self.get_copy(copy_ref)
            cid = copy.get("copy_id") if copy else norm_text(copy_ref)
            receipts = [r for r in receipts if norm_text(r.get("copy_id")) == norm_text(cid) or norm_text(r.get("派送单号")) == norm_text(copy_ref)]
        if report_code:
            receipts = [r for r in receipts if norm_text(r.get("report_code")) == norm_text(report_code)]
        if version is not None:
            receipts = [r for r in receipts if norm_version(r.get("report_version")) == version]
        if receiver:
            receipts = [r for r in receipts if self._grant_principal(r) == norm_text(receiver) or norm_text(r.get("接收方")) == norm_text(receiver)]

        matches = []
        for receipt in receipts:
            mismatches = []
            if scope_keys is not None:
                actual = sorted(self.canonical_chapter_key(k) for k in receipt.get("chapter_keys", []))
                if actual != scope_keys:
                    mismatches.append({"field": "chapter_scope", "expected": scope_keys, "actual": actual})
            if grant_ids:
                actual_ids = sorted(str(b.get("grant_id")) for a in receipt.get("authorization_snapshot", []) for b in a.get("basis", []) if b.get("grant_id"))
                wanted_ids = sorted(str(g) for g in grant_ids)
                if actual_ids != wanted_ids:
                    mismatches.append({"field": "grant_ids", "expected": wanted_ids, "actual": actual_ids})
            digest = digest_object(receipt.get("chapter_manifest") or [])
            if receipt.get("version_digest") and receipt.get("version_digest") != digest:
                mismatches.append({"field": "version_digest", "message": "回执清单摘要不一致"})
            matches.append({"receipt": receipt, "valid": not mismatches, "mismatches": mismatches})

        exact = next((m for m in matches if m["valid"]), None)
        if exact is not None:
            receipt = exact["receipt"]
            return {
                "ok": True, "valid": True, "matched": True,
                **exact, **receipt,
                "receipt": receipt,
                "receipts": [m["receipt"] for m in matches],
            }
        if matches:
            return {"ok": False, "valid": False, "matched": False,
                    "message": "找到同版次接收方回执，但章节授权范围不匹配", "matches": matches,
                    "receipts": [m["receipt"] for m in matches]}
        return {"ok": False, "valid": False, "matched": False, "message": "未找到与报告版次、接收方和章节授权一致的真实签收", "receipts": []}

    find_receipt = verify_receipt
    get_receipt = verify_receipt

    def list_receipts(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        data = self._payload(args, kwargs)
        report_code = self._first(data, "report_code", "报告编码")
        receiver = self._first(data, "receiver", "principal", "接收方")
        rows = list(store.rows("report_receipts"))
        if report_code:
            rows = [r for r in rows if norm_text(r.get("report_code")) == norm_text(report_code)]
        if receiver:
            rows = [r for r in rows if self._grant_principal(r) == norm_text(receiver)]
        return rows

    check_receipt = verify_receipt
    verify_delivery = verify_receipt
    verify_signed_receipt = verify_receipt
    get_signed_receipt = verify_receipt

    # ---------- 演示场景 ----------

    def seed_demo_scenario(self, reset: bool = True, **kwargs: Any) -> dict[str, Any]:
        """构造甲/乙与两个实验同名章节的验收场景。"""
        if reset:
            for table in ["report_chapter_grant", "report_versions", "report_receipts",
                          "report_delivery_details", "revocation_conflicts"]:
                store.rows(table).clear()
            dist_rows = store.rows("report_dist")
            dist_rows[:] = [r for r in dist_rows if not r.get("受控副本")]
            report_rows = store.rows("report_gen")
            report_rows[:] = [r for r in report_rows if norm_text(r.get("报告编码")) not in {"RPT-A", "RPT-B"}]

        scenario_chapters = {
            "EXP-A": [
                {"chapter_key": "summary", "chapter_name": "报告摘要", "content": "A 实验摘要"},
                {"chapter_key": "metric:METR-A", "chapter_name": "指标章节·METR-A", "metric_codes": ["METR-A"], "content": "A 指标结果"},
                {"chapter_key": "significance", "chapter_name": "公共显著性", "content": "A 公共显著性结论"},
                {"chapter_key": "attribution", "chapter_name": "归因明细", "content": "A 归因因子明细"},
            ],
            "EXP-B": [
                {"chapter_key": "summary", "chapter_name": "报告摘要", "content": "B 实验摘要"},
                {"chapter_key": "metric:METR-B", "chapter_name": "指标章节·METR-B", "metric_codes": ["METR-B"], "content": "B 指标结果"},
                {"chapter_key": "significance", "chapter_name": "公共显著性", "content": "B 公共显著性结论"},
                {"chapter_key": "attribution", "chapter_name": "归因明细", "content": "B 归因因子明细"},
            ],
        }
        reports = []
        for exp in ["EXP-A", "EXP-B"]:
            report = {
                "id": next_id("report_gen"),
                "status": "已完成",
                "pending": False,
                "abnormal": False,
                "报告编码": f"RPT-{exp[-1]}",
                "实验编码": exp,
                "报告模板": "受控章节模板",
                "数据窗口": "最近7天",
                "生成状态": "已完成",
                "章节定义": scenario_chapters[exp],
            }
            store.rows("report_gen").append(report)
            built = self.build_version(report, selected_chapters=["summary", "metric", "significance", "attribution"], version=1)
            reports.append(report)
        grants = [
            {"principal": "甲", "experiment_code": "EXP-A", "scope": "public", "basis": "甲的公开范围授权"},
            {"principal": "乙", "experiment_code": "EXP-A", "scope": "public", "basis": "乙的公开范围授权"},
            {"principal": "乙", "experiment_code": "EXP-A", "scope": "attribution:detail", "basis": "乙的归因明细专项授权"},
            # 甲在 EXP-B 有归因授权，但不能串到 EXP-A 的同名“归因明细”。
            {"principal": "甲", "experiment_code": "EXP-B", "scope": "attribution:detail", "basis": "甲仅在 B 实验有归因授权"},
        ]
        created = [self.grant_chapter(**g) for g in grants]
        return {
            "ok": True,
            "message": "已载入甲/乙、EXP-A/EXP-B 同名章节和差异化授权场景",
            "reports": reports,
            "grants": created,
            "principals": ["甲", "乙"],
            "experiments": ["EXP-A", "EXP-B"],
        }


def metric_code_in_row(row: dict[str, Any], exp: str) -> bool:
    return bool(exp) and exp in norm_text(row.get("作业名称"))


def copy_deep(value: Any) -> Any:
    return copy.deepcopy(value)


controlled_delivery = ControlledReportService()

# 常见命名别名，便于不同测试/调用习惯导入。
ReportDeliveryService = ControlledReportService
ControlledReportDistributionService = ControlledReportService
ChapterPermissionService = ControlledReportService
