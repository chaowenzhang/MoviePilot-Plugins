import html
import re
import time
from typing import Optional
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

import httpx2 as httpx

from .bt_torrent import BencodeError, parse_torrent_bytes

DEFAULT_BASE = "https://10002.baidubaidu.win"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


class BtSiteError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _build_client(timeout: float = 20.0) -> httpx.Client:
    return httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        trust_env=False,
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        },
    )


def _clean_inline(value: str) -> str:
    text = re.sub(r"<[^>]+>", "", value or "")
    text = html.unescape(text).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _abs(base: str, url: str) -> str:
    return urljoin(base if base.endswith("/") else base + "/", html.unescape(url or ""))


def _int_or_none(value: str) -> Optional[int]:
    try:
        return int(str(value).replace(",", "").strip())
    except Exception:
        return None


def _extract_tid(value: str) -> Optional[str]:
    text = str(value or "").strip()
    if text.isdigit():
        return text
    match = re.search(r"(?:[?&](?:amp;)?tid=|viewthread[^0-9]*?tid[=/])(\d+)", text)
    return match.group(1) if match else None


class BtSiteClient:
    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        timeout: float = 20.0,
        min_interval: float = 0.5,
    ):
        base = (base_url or DEFAULT_BASE).strip()
        if not base:
            base = DEFAULT_BASE
        self.base = base if base.endswith("/") else base + "/"
        self.username = (username or "").strip()
        self.password = (password or "").strip()
        self.timeout = float(timeout or 20.0)
        self.min_interval = max(0.0, float(min_interval or 0.0))
        self.client = _build_client(timeout=self.timeout)
        self._last_request = 0.0
        self._formhash: Optional[str] = None
        self._formhash_at = 0.0
        self._thread_cache: dict = {}
        self._torrent_cache: dict = {}
        self._last_search: dict = {}

    def close(self) -> None:
        try:
            self.client.close()
        except Exception:
            pass

    def cookie_header(self) -> str:
        """返回当前登录会话的 Cookie 请求头，供宿主下载种子时使用。"""
        try:
            return "; ".join(f"{key}={value}" for key, value in dict(self.client.cookies).items())
        except Exception:
            return ""

    @property
    def user_agent(self) -> str:
        """当前客户端使用的浏览器标识。"""
        return USER_AGENT

    def _wait(self) -> None:
        if self.min_interval <= 0:
            return
        now = time.monotonic()
        delay = self.min_interval - (now - self._last_request)
        if delay > 0:
            time.sleep(delay)
        self._last_request = time.monotonic()

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        self._wait()
        self._last_request = time.monotonic()
        kwargs.setdefault("timeout", self.timeout)
        url = _abs(self.base, path)
        try:
            resp = self.client.request(method, url, **kwargs)
        except httpx.HTTPError:
            raise BtSiteError("BT 站点网络请求失败，请检查站点地址与网络")
        if resp.status_code == 429:
            raise BtSiteError("BT 站点请求过于频繁（HTTP 429），请稍后重试")
        if resp.status_code == 403:
            raise BtSiteError("BT 站点拒绝访问（HTTP 403）")
        if resp.status_code >= 500:
            raise BtSiteError(f"BT 站点服务器错误（HTTP {resp.status_code}）")
        return resp

    @staticmethod
    def _discuz_uid(page_html: str) -> int:
        match = re.search(r"discuz_uid\s*=\s*'(\d+)'", page_html or "")
        return int(match.group(1)) if match else 0

    @staticmethod
    def _looks_like_login(resp: httpx.Response) -> bool:
        url = str(resp.url or "")
        if "member.php?mod=logging&action=login" in url or "member.php?mod=register" in url:
            return True
        text = resp.text or ""
        return 'id="loginform_' in text and "请登录后继续访问网站" in text

    def login(self) -> dict:
        if not self.username or not self.password:
            raise BtSiteError("未配置 BT 站点用户名或密码")
        page = self._request("GET", "member.php?mod=logging&action=login")
        if page.status_code != 200:
            raise BtSiteError(f"BT 站点登录页返回 HTTP {page.status_code}")
        page_text = page.text or ""
        if "请登录后继续访问网站" not in page_text and "loginform_" not in page_text:
            if self._discuz_uid(page_text) > 0:
                return {"ok": True}
            raise BtSiteError("BT 站点登录页结构异常（可能站点改版或维护）")
        form_match = re.search(r'<form[^>]*id="loginform_[^"]*"[^>]*>', page_text, re.S)
        if not form_match:
            raise BtSiteError("未找到 BT 站点登录表单（可能需要验证码或页面已变更）")
        tag = form_match.group(0)
        action_match = re.search(r'action="([^"]+)"', tag)
        action = html.unescape(action_match.group(1)) if action_match else "member.php?mod=logging&action=login"
        end = page_text.find("</form>", form_match.start())
        form_html = page_text[form_match.start() : end + 7 if end >= 0 else len(page_text)]
        if re.search(r'name="seccodeverify"|id="seccodeverify"|seccode_', form_html, re.I):
            raise BtSiteError("BT 站点登录要求验证码，无法自动登录")
        fh_match = re.search(r'name="formhash"\s+value="([^"]+)"', form_html)
        if not fh_match:
            raise BtSiteError("BT 站点登录表单缺少 formhash")
        formhash = fh_match.group(1)
        ref_match = re.search(r'name="referer"\s+value="([^"]*)"', form_html)
        referer = html.unescape(ref_match.group(1)) if ref_match else self.base
        data = {
            "formhash": formhash,
            "referer": referer,
            "loginfield": "username",
            "username": self.username,
            "password": self.password,
            "questionid": "0",
            "answer": "",
            "cookietime": "2592000",
            "loginsubmit": "true",
        }
        resp = self._request(
            "POST",
            action,
            data=data,
            headers={
                "Referer": str(page.url),
                "Origin": self.base.rstrip("/"),
                "X-Requested-With": "XMLHttpRequest",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        uid = self._discuz_uid(resp.text or "")
        if uid <= 0 and resp.status_code == 200 and "succeedmessage" not in (resp.text or ""):
            try:
                chk = self._request("GET", "index.php")
                uid = self._discuz_uid(chk.text or "")
            except BtSiteError:
                uid = 0
        if uid > 0 or "succeedmessage" in (resp.text or ""):
            return {"ok": True}
        msg = ""
        em = re.search(
            r'<div[^>]*class="[^"]*alert_error[^"]*"[^>]*>(.*?)</div>',
            resp.text or "",
            re.S,
        )
        if em:
            msg = _clean_inline(em.group(1))
        for secret in (self.username, self.password):
            if secret:
                msg = msg.replace(secret, "***")
        msg = re.sub(r"[A-Za-z0-9_\-]{20,}", "***", msg)[:160]
        raise BtSiteError("BT 站点登录失败" + (f"：{msg}" if msg else "（用户名或密码错误/需要验证）"))

    def _get_search_formhash(self) -> str:
        now = time.monotonic()
        if self._formhash and (now - self._formhash_at) < 300:
            return self._formhash
        resp = self._request("GET", "search.php")
        if self._looks_like_login(resp):
            raise BtSiteError("BT 站点登录状态已失效，请重新登录")
        scope_match = re.search(r'<form[^>]*class="searchform"[^>]*>.*?</form>', resp.text or "", re.S)
        scope = scope_match.group(0) if scope_match else (resp.text or "")
        fh = re.search(r'name="formhash"\s+value="([^"]+)"', scope)
        if not fh:
            raise BtSiteError("未在 BT 搜索页找到 formhash")
        self._formhash = fh.group(1)
        self._formhash_at = now
        return self._formhash

    def search(self, keyword: str, page: int = 1) -> dict:
        keyword = (keyword or "").strip()
        if not keyword:
            raise BtSiteError("搜索关键词不能为空")
        try:
            page_num = max(1, int(page or 1))
        except (TypeError, ValueError):
            page_num = 1
        fh = self._get_search_formhash()
        last = self._last_search
        use_saved = (
            page_num > 1
            and bool(last.get("searchid"))
            and last.get("keyword") == keyword
        )
        if use_saved:
            query = urlencode(
                {
                    "mod": "forum",
                    "searchid": last.get("searchid"),
                    "orderby": "lastpost",
                    "ascdesc": "desc",
                    "searchsubmit": "yes",
                    "page": page_num,
                }
            )
            resp = self._request(
                "GET",
                f"search.php?{query}",
                headers={"Referer": last.get("url") or self.base + "search.php"},
            )
        else:
            path = "search.php?mod=forum"
            data = {
                "formhash": fh,
                "srchtxt": keyword,
                "searchsubmit": "yes",
                "mod": "forum",
            }
            if page_num > 1:
                path += f"&page={page_num}"
                data["page"] = str(page_num)
            resp = self._request(
                "POST",
                path,
                data=data,
                headers={"Referer": self.base + "search.php", "Origin": self.base.rstrip("/")},
            )
        if self._looks_like_login(resp):
            raise BtSiteError("BT 站点登录状态已失效，请重新登录")
        page_html = resp.text or ""
        total = 0
        tm = re.search(r"相关内容\s*(\d+)\s*个", _clean_inline(page_html))
        if tm:
            total = int(tm.group(1))
        page_count = 1
        pcm = re.search(r"共\s*(\d+)\s*页", page_html)
        if pcm:
            page_count = int(pcm.group(1))
        if page_num == 1:
            searchid = ""
            try:
                searchid = parse_qs(urlparse(str(resp.url)).query).get("searchid", [""])[0]
            except Exception:
                searchid = ""
            if not searchid:
                sm = re.search(r'name="searchid"\s+value="([^"]+)"', page_html)
                if sm:
                    searchid = sm.group(1)
            self._last_search = {
                "keyword": keyword,
                "searchid": searchid,
                "url": str(resp.url),
            }
        results = []
        for tid_s, block in re.findall(r'<li class="pbw" id="(\d+)">(.*?)</li>', page_html, re.S):
            hm = re.search(r'<h3[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
            if not hm:
                continue
            href = html.unescape(hm.group(1))
            title = _clean_inline(hm.group(2))
            ps = re.findall(r"<p[^>]*>(.*?)</p>", block, re.S)
            date = author = ""
            if len(ps) >= 3:
                spans = [_clean_inline(x) for x in re.findall(r"<span[^>]*>(.*?)</span>", ps[2], re.S)]
                if spans:
                    date = spans[0]
                for sp in spans[1:]:
                    if sp and sp != "-" and not sp.isdigit() and sp != "高清剧集网":
                        author = sp
                        break
            fid_match = re.search(r"forum-(\d+)-", href) or re.search(r"fid=(\d+)", href)
            fid = fid_match.group(1) if fid_match else ""
            results.append(
                {
                    "tid": int(tid_s) if str(tid_s).isdigit() else str(tid_s),
                    "title": title,
                    "fid": fid,
                    "url": f"forum.php?mod=viewthread&tid={tid_s}",
                    "author": author,
                    "date": date,
                }
            )
        return {"items": results, "total": total, "page_count": page_count}

    @staticmethod
    def _attachment_aid(raw_url: str) -> Optional[int]:
        try:
            token = parse_qs(urlparse(_abs("", raw_url)).query).get("aid", [None])[0]
        except Exception:
            token = None
        if not token:
            return None
        if str(token).isdigit():
            return int(token)
        try:
            import base64

            pad = "=" * (-len(token) % 4)
            decoded = base64.b64decode(token + pad).decode("utf-8", "strict")
            parts = decoded.split("|")
            if parts and parts[0].isdigit():
                return int(parts[0])
        except Exception:
            pass
        return None

    def get_thread(self, tid: str) -> dict:
        tid_value = _extract_tid(str(tid)) or str(tid or "").strip()
        if not tid_value:
            raise BtSiteError("无效的帖子 ID")
        if tid_value in self._thread_cache:
            return self._thread_cache[tid_value]
        resp = self._request(
            "GET",
            f"forum.php?mod=viewthread&tid={tid_value}",
            headers={"Referer": self.base + "forum.php"},
        )
        if self._looks_like_login(resp):
            raise BtSiteError("BT 站点登录状态已失效，请重新登录")
        if resp.status_code != 200:
            raise BtSiteError(f"BT 帖子页返回 HTTP {resp.status_code}")
        page_html = resp.text or ""
        if "thread_subject" not in page_html:
            notice = _clean_inline(page_html)[:160]
            raise BtSiteError(f"未找到 BT 帖子标题（可能帖子不存在或无权查看）：{notice}")
        title_match = re.search(r'<span id="thread_subject">(.*?)</span>', page_html, re.S)
        title = _clean_inline(title_match.group(1)) if title_match else ""
        attachments = []
        seen_aids = set()
        att_re = re.compile(
            r'<a href="(forum\.php\?mod=attachment&amp;aid=[^"]+)"[^>]*>([^<]+)</a>(?:\s*<em class="xg1">\(([^)]+)\)</em>)?',
            re.S,
        )
        for match in att_re.finditer(page_html):
            raw_url = html.unescape(match.group(1))
            display = _clean_inline(match.group(2))
            size_text = _clean_inline(match.group(3)) if match.group(3) else None
            if not display.lower().endswith(".torrent") and "torrent" not in display.lower():
                continue
            aid = self._attachment_aid(raw_url)
            if aid is None:
                prev = page_html[max(0, match.start() - 600) : match.start()]
                found = re.findall(r'id="attach_(\d+)"', prev)
                aid = int(found[-1]) if found else None
            if aid is not None and aid in seen_aids:
                continue
            if aid is not None:
                seen_aids.add(aid)
            attachments.append(
                {
                    "aid": aid,
                    "filename": display,
                    "size_text": size_text,
                    "download_url": _abs(self.base, raw_url),
                    "_raw_url": raw_url,
                }
            )
        post_match = re.search(
            r'<td class="t_f"[^>]*id="postmessage_\d+"[^>]*>(.*?)</td>',
            page_html,
            re.S,
        )
        content_text = _clean_inline(post_match.group(1)) if post_match else ""
        for att in attachments:
            att.pop("_raw_url", None)
        result = {
            "tid": int(tid_value) if str(tid_value).isdigit() else tid_value,
            "title": title,
            "attachments": attachments,
            "content_text": content_text,
        }
        self._thread_cache[tid_value] = result
        return result

    def download_torrent(self, tid: str, aid=None) -> bytes:
        tid_value = _extract_tid(str(tid)) or str(tid or "").strip()
        cache_key = (tid_value, str(aid) if aid is not None else "")
        if cache_key in self._torrent_cache:
            return self._torrent_cache[cache_key]
        raw_url = None
        try:
            thread = self.get_thread(tid_value)
            attachments = thread.get("attachments") or []
            if aid is not None:
                try:
                    aid_int = int(aid)
                except (TypeError, ValueError):
                    aid_int = None
                for att in attachments:
                    if (aid_int is not None and att.get("aid") == aid_int) or str(att.get("aid")) == str(aid):
                        raw_url = att.get("download_url")
                        break
            if raw_url is None and attachments:
                raw_url = attachments[0].get("download_url")
        except BtSiteError:
            raw_url = None
        if not raw_url:
            if aid is None:
                raise BtSiteError("帖子中未找到可下载的 .torrent 附件")
            raw_url = _abs(self.base, f"forum.php?mod=attachment&aid={aid}")
        resp = self._request(
            "GET",
            raw_url,
            headers={"Referer": f"{self.base}forum.php"},
            timeout=max(self.timeout, 60.0),
        )
        if self._looks_like_login(resp):
            raise BtSiteError("BT 站点附件下载需要登录（登录状态可能已过期）")
        if resp.status_code != 200:
            raise BtSiteError(f"BT 站点附件下载返回 HTTP {resp.status_code}")
        content_type = (resp.headers.get("content-type") or "").lower()
        if "text/html" in content_type:
            raise BtSiteError("BT 站点附件下载返回了 HTML 页面而非种子文件")
        body = resp.content or b""
        if not body or not body.lstrip().startswith(b"d"):
            raise BtSiteError("下载内容不是有效的种子文件")
        try:
            parse_torrent_bytes(body)
        except BencodeError as exc:
            raise BtSiteError(f"种子文件解析校验失败：{exc}")
        self._torrent_cache[cache_key] = body
        return body

    def download_attachment(self, tid: str, aid) -> bytes:
        return self.download_torrent(tid, aid)

    def torrent_from_tid(self, tid: str, aid=None) -> dict:
        data = self.download_torrent(tid, aid)
        return {"tid": str(tid), "data": data}

    def thread(self, tid: str) -> dict:
        return self.get_thread(tid)


__all__ = ["BtSiteClient", "BtSiteError"]
