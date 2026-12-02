"""기상청 예보·특보 수집에 공통으로 사용하는 로그인과 세션 도구."""

from __future__ import annotations

import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

import time

from services.runtime_config import setting


KMA_BASE_URL = setting("collection", "kmaPortalUrl")
KMA_PORTAL_URL = f"{KMA_BASE_URL}/data/rmt/rmtList.do?code=410&pgmNo=571"
KMA_DEFAULT_PURPOSE = "F00408"  # 학술/연구
KMA_RETRY_INTERVAL_SECONDS = 3
KMA_NOTICE_INTERVAL_SECONDS = 30
KMA_SESSION_WAIT_SECONDS = 30
KMA_FILE_WAIT_SECONDS = 10 * 60


class KmaSessionExpiredError(RuntimeError):
    """장시간 다운로드 중 기상청 로그인 세션이 만료된 경우."""


def _request_timeout(timeout_ms: int) -> int:
    return timeout_ms if timeout_ms else 0


def _deadline(timeout_ms: int) -> float:
    requested_seconds = timeout_ms / 1_000 if timeout_ms else KMA_FILE_WAIT_SECONDS
    return time.monotonic() + min(requested_seconds, KMA_FILE_WAIT_SECONDS)


def _session_status(context, timeout_ms: int):
    check_timeout = min(timeout_ms, 30_000) if timeout_ms else 30_000
    try:
        response = context.request.post(
            f"{KMA_BASE_URL}/cmmn/loginSessionCheck.do",
            timeout=check_timeout,
        )
        return response.json().get("data")
    except Exception:
        return None


def _check_download_session(context, item, timeout_ms: int) -> None:
    status = _session_status(context, timeout_ms)
    if status is not None and str(status).strip() != "2":
        raise KmaSessionExpiredError(
            f"기상청 로그인 세션이 만료되었습니다({item}, 세션 상태={status!r})."
        )


def _validate_login_result(result: dict) -> None:
    message = result.get("msg", "")
    if message in {"stand", "failLogin", "warnLogin", "warnLogin1", "warnLogin2", "lockLogin"}:
        raise RuntimeError("기상청 로그인에 실패했습니다. 계정과 비밀번호를 확인하세요.")

    account = result.get("data") if isinstance(result.get("data"), dict) else {}
    if account.get("qscncYn") == "Y":
        raise RuntimeError("기상청 계정이 휴면 상태입니다. 홈페이지에서 휴면 해제를 먼저 진행하세요.")
    if account.get("reAgreeYn") == "Y":
        raise RuntimeError("기상청 계정의 약관 재동의가 필요합니다. 홈페이지에서 재동의하세요.")


def _wait_for_kma_session(context, result: dict, timeout_ms: int) -> None:
    wait_seconds = (
        KMA_SESSION_WAIT_SECONDS
        if timeout_ms == 0
        else max(10, min(timeout_ms / 1_000, KMA_SESSION_WAIT_SECONDS))
    )
    deadline = time.monotonic() + wait_seconds
    last_session_data = None
    print("  기상청 로그인 응답을 받았습니다. 세션 활성화를 확인합니다...")
    while True:
        try:
            check = context.request.post(
                f"{KMA_BASE_URL}/cmmn/loginSessionCheck.do",
                timeout=_request_timeout(timeout_ms),
            )
            check_result = check.json()
            last_session_data = check_result.get("data")
            if str(last_session_data).strip() == "2":
                print("  기상청 로그인 완료")
                return
        except Exception:
            last_session_data = "응답 해석 실패"

        if time.monotonic() >= deadline:
            raise RuntimeError(
                "기상청 로그인 응답은 받았지만 로그인 세션이 활성화되지 않았습니다. "
                "홈페이지에서 추가 동의/계정 안내가 표시되는지 확인하세요. "
                f"(로그인 code={result.get('code', '')!r}, "
                f"msg={result.get('msg', '')!r}, 세션 상태={last_session_data!r})"
            )
        time.sleep(1)


def login_kma(context, username: str, password: str, timeout_ms: int):
    """기상청 예보 페이지의 로그인 팝업을 사용해 브라우저 세션을 만든다."""
    page = context.new_page()
    page.set_default_timeout(timeout_ms)
    page.set_default_navigation_timeout(timeout_ms)
    response = page.goto(KMA_PORTAL_URL, wait_until="domcontentloaded", timeout=timeout_ms)
    if response is not None and not response.ok:
        raise RuntimeError(f"기상청 페이지 접속 실패: HTTP {response.status}")

    try:
        page.locator("#loginBtn").click()
        page.locator("#loginPop").wait_for(state="visible")
        page.locator("#loginId").fill(username)
        page.locator("#passwordNo").fill(password)
        with page.expect_response(
            lambda item: "/login/loginAjax.do" in item.url,
            timeout=timeout_ms,
        ) as login_info:
            page.locator("#loginbtn").click()
        login_response = login_info.value
    except Exception as exc:
        raise RuntimeError("기상청 로그인 화면을 자동으로 처리하지 못했습니다.") from exc

    if not login_response.ok:
        raise RuntimeError(f"기상청 로그인 요청 실패: HTTP {login_response.status}")
    try:
        result = login_response.json()
    except Exception as exc:
        raise RuntimeError("기상청 로그인 응답을 읽을 수 없습니다.") from exc

    _validate_login_result(result)
    _wait_for_kma_session(context, result, timeout_ms)
    try:
        page.evaluate(
            """
            () => {
              if (typeof GDSsessionExpireTime !== 'undefined') {
                GDSsessionExpireTime = Date.now() + 24 * 60 * 60 * 1000;
              }
            }
            """
        )
    except Exception:
        pass
    return page
