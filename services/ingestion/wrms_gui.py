"""WRMS·금강홍수통제소 수문자료 및 기상청 특보·태풍 다운로드 화면."""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
DEFAULT_OUTPUT = PROJECT_ROOT / "AI" / "output"
WRMS_EARLIEST_MONTH = "2019-01"


def completed_month_count(start: str, today: date | None = None) -> int:
    """시작 월부터 현재 월 직전의 완료된 월까지 개수를 반환한다."""
    start_date = datetime.strptime(start, "%Y-%m").date()
    current = today or date.today()
    start_index = start_date.year * 12 + start_date.month - 1
    current_index = current.year * 12 + current.month - 1
    return max(current_index - start_index, 1)


def month_count_through_current(start: str, today: date | None = None) -> int:
    """시작 월부터 현재 월을 포함한 개월 수를 반환한다."""
    try:
        start_date = datetime.strptime(start, "%Y-%m").date()
    except ValueError as exc:
        raise ValueError("시작 월은 YYYY-MM 형식으로 입력하세요. (예: 2025-01)") from exc

    current = today or date.today()
    start_index = start_date.year * 12 + start_date.month - 1
    current_index = current.year * 12 + current.month - 1
    if start_index > current_index:
        raise ValueError("자동 계산 시 시작 월은 현재 월보다 이후일 수 없습니다.")
    return current_index - start_index + 1


@dataclass(frozen=True)
class DownloadSettings:
    start: str
    months: int
    output: Path
    use_wrms: bool
    use_geumriver: bool
    use_weather_warning: bool
    use_typhoon_forecast: bool
    use_short_term_forecast: bool
    use_radar_observation: bool
    use_processed_training: bool
    wrms_username: str = ""
    wrms_password: str = ""
    kma_username: str = ""
    kma_password: str = ""
    data_service_key: str = ""
    headed: bool = False
    overwrite: bool = False


def validate_settings(settings: DownloadSettings) -> None:
    try:
        datetime.strptime(settings.start, "%Y-%m")
    except ValueError as exc:
        raise ValueError("시작 월은 YYYY-MM 형식으로 입력하세요. (예: 2025-01)") from exc

    if settings.months < 1:
        raise ValueError("개월 수는 1 이상이어야 합니다.")
    selected = (
        settings.use_wrms,
        settings.use_geumriver,
        settings.use_weather_warning,
        settings.use_typhoon_forecast,
        settings.use_short_term_forecast,
        settings.use_radar_observation,
        settings.use_processed_training,
    )
    if not any(selected):
        raise ValueError("하나 이상의 자료를 선택하세요.")
    if settings.use_wrms and (not settings.wrms_username or not settings.wrms_password):
        raise ValueError("WRMS 아이디와 비밀번호를 입력하세요.")
    needs_kma_login = (
        settings.use_weather_warning
        or settings.use_typhoon_forecast
        or settings.use_short_term_forecast
    )
    if needs_kma_login and (not settings.kma_username or not settings.kma_password):
        raise ValueError("기상청 아이디와 비밀번호를 입력하세요.")
    if settings.use_radar_observation and not settings.data_service_key:
        raise ValueError("공공데이터포털 일반 인증키를 입력하세요.")


def build_command(settings: DownloadSettings) -> list[str]:
    """비밀번호를 제외한 실행 명령을 만든다."""
    command = [
        sys.executable,
        "-u",
        str(SCRIPT_DIR / "wrms_downloader.py"),
        "--start",
        settings.start,
        "--months",
        str(settings.months),
        "--output",
        str(settings.output),
    ]

    sources = []
    if settings.use_wrms:
        sources.append("wrms")
        command.extend(["--username", settings.wrms_username])
    if settings.use_geumriver:
        sources.append("geumriver")
    if settings.use_weather_warning:
        sources.append("weather-warning")
    if settings.use_typhoon_forecast:
        sources.append("typhoon-forecast")
    if settings.use_short_term_forecast:
        sources.append("short-term-forecast")
    if settings.use_radar_observation:
        sources.append("radar-observation")
    if settings.use_processed_training:
        sources.append("processed-training")
    command.extend(["--sources", *sources])
    needs_kma_login = any(
        source in sources
        for source in ("weather-warning", "typhoon-forecast", "short-term-forecast")
    )
    if needs_kma_login:
        command.extend(["--kma-username", settings.kma_username])
    if settings.headed:
        command.append("--headed")
    if settings.overwrite:
        command.append("--overwrite")
    return command


def build_environment(settings: DownloadSettings) -> dict[str, str]:
    """계정 비밀번호는 파일이나 명령줄이 아닌 자식 프로세스 환경에만 넣는다."""
    environment = os.environ.copy()
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONUNBUFFERED"] = "1"
    if settings.use_wrms:
        environment["WRMS_PASSWORD"] = settings.wrms_password
    if (
        settings.use_weather_warning
        or settings.use_typhoon_forecast
        or settings.use_short_term_forecast
    ):
        environment["KMA_PASSWORD"] = settings.kma_password
    if settings.use_radar_observation:
        environment["DATA_GO_KR_SERVICE_KEY"] = settings.data_service_key
    return environment


class DownloaderApp:
    POLL_INTERVAL_MS = 100

    def __init__(self, root) -> None:
        import tkinter as tk
        from tkinter import ttk
        from tkinter.scrolledtext import ScrolledText

        self.root = root
        self.tk = tk
        self.ttk = ttk
        self.message_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self.process: subprocess.Popen[str] | None = None
        self.closing = False

        root.title("비룡 저수지 · 유역 수문 · 기상특보 자료 다운로드")
        root.geometry("860x1010")
        root.minsize(740, 860)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.start_var = tk.StringVar(value=WRMS_EARLIEST_MONTH)
        self.months_var = tk.StringVar(value=str(month_count_through_current(WRMS_EARLIEST_MONTH)))
        self.auto_months_var = tk.BooleanVar(value=True)
        self.output_var = tk.StringVar(value=str(DEFAULT_OUTPUT))
        self.use_wrms_var = tk.BooleanVar(value=True)
        self.use_geumriver_var = tk.BooleanVar(value=True)
        self.use_weather_warning_var = tk.BooleanVar(value=True)
        self.use_typhoon_forecast_var = tk.BooleanVar(value=True)
        self.use_short_term_forecast_var = tk.BooleanVar(value=True)
        self.use_radar_observation_var = tk.BooleanVar(value=False)
        self.use_processed_training_var = tk.BooleanVar(value=True)
        self.wrms_username_var = tk.StringVar(value="")
        self.wrms_password_var = tk.StringVar()
        self.kma_username_var = tk.StringVar()
        self.kma_password_var = tk.StringVar()
        self.data_service_key_var = tk.StringVar()
        self.show_passwords_var = tk.BooleanVar(value=False)
        self.headed_var = tk.BooleanVar(value=False)
        self.overwrite_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="입력 후 다운로드 시작을 누르세요.")

        outer = ttk.Frame(root, padding=16)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(3, weight=1)

        period = ttk.LabelFrame(outer, text="다운로드 범위", padding=12)
        period.grid(row=0, column=0, sticky="ew")
        period.columnconfigure(1, weight=1)
        ttk.Label(period, text="시작 월").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=4)
        ttk.Entry(period, textvariable=self.start_var, width=16).grid(row=0, column=1, sticky="w", pady=4)
        ttk.Label(period, text="비룡 최초 자료: 2019-01").grid(
            row=0, column=2, sticky="w", padx=(8, 0), pady=4
        )
        ttk.Label(period, text="개월 수").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=4)
        self.months_spinbox = ttk.Spinbox(
            period, from_=1, to=240, textvariable=self.months_var, width=14
        )
        self.months_spinbox.grid(
            row=1, column=1, sticky="w", pady=4
        )
        ttk.Checkbutton(
            period,
            text="현재 월까지 자동 계산",
            variable=self.auto_months_var,
            command=self.update_months_mode,
        ).grid(row=1, column=2, sticky="w", padx=(8, 0), pady=4)
        ttk.Label(period, text="저장 폴더").grid(row=2, column=0, sticky="w", padx=(0, 10), pady=4)
        ttk.Entry(period, textvariable=self.output_var).grid(row=2, column=1, sticky="ew", pady=4)
        ttk.Button(period, text="찾아보기", command=self.choose_output).grid(
            row=2, column=2, padx=(8, 0), pady=4
        )

        accounts = ttk.LabelFrame(outer, text="자료 및 로그인", padding=12)
        accounts.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        accounts.columnconfigure(1, weight=1)
        accounts.columnconfigure(3, weight=1)

        ttk.Checkbutton(
            accounts,
            text="WRMS 비룡 저수지",
            variable=self.use_wrms_var,
            command=self.update_account_states,
        ).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 5))
        ttk.Label(accounts, text="WRMS 아이디").grid(row=1, column=0, sticky="w", padx=(22, 8), pady=4)
        self.wrms_username_entry = ttk.Entry(accounts, textvariable=self.wrms_username_var)
        self.wrms_username_entry.grid(row=1, column=1, sticky="ew", pady=4)
        ttk.Label(accounts, text="비밀번호").grid(row=1, column=2, sticky="w", padx=(12, 8), pady=4)
        self.wrms_password_entry = ttk.Entry(accounts, textvariable=self.wrms_password_var, show="●")
        self.wrms_password_entry.grid(row=1, column=3, sticky="ew", pady=4)

        ttk.Separator(accounts).grid(row=2, column=0, columnspan=4, sticky="ew", pady=9)
        ttk.Checkbutton(
            accounts,
            text="금강홍수통제소 유역강우 + 삼가천 하류 수위·유량",
            variable=self.use_geumriver_var,
        ).grid(row=3, column=0, columnspan=4, sticky="w", pady=(0, 5))
        ttk.Label(
            accounts,
            text="보은권 4개 강우계 근사와 탄부교 관측을 월별 10분 CSV로 저장",
        ).grid(row=4, column=0, columnspan=4, sticky="w", padx=(22, 0), pady=(0, 4))

        ttk.Separator(accounts).grid(row=5, column=0, columnspan=4, sticky="ew", pady=9)
        ttk.Label(accounts, text="기상자료개방포털 웹 수집").grid(
            row=6, column=0, columnspan=4, sticky="w", pady=(0, 5)
        )
        portal_options = ttk.Frame(accounts)
        portal_options.grid(row=7, column=0, columnspan=4, sticky="w", padx=(22, 0), pady=3)
        ttk.Checkbutton(
            portal_options,
            text="기상특보(보은)",
            variable=self.use_weather_warning_var,
            command=self.update_account_states,
        ).grid(row=0, column=0, sticky="w")
        ttk.Checkbutton(
            portal_options,
            text="태풍예보",
            variable=self.use_typhoon_forecast_var,
            command=self.update_account_states,
        ).grid(row=0, column=1, sticky="w", padx=(14, 0))
        ttk.Checkbutton(
            portal_options,
            text="과거 단기예보·시점별 향후 12시간 강우(2019~)",
            variable=self.use_short_term_forecast_var,
            command=self.update_account_states,
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(5, 0))

        ttk.Label(accounts, text="기상청 아이디").grid(row=8, column=0, sticky="w", padx=(22, 8), pady=4)
        self.kma_username_entry = ttk.Entry(accounts, textvariable=self.kma_username_var)
        self.kma_username_entry.grid(row=8, column=1, sticky="ew", pady=4)
        ttk.Label(accounts, text="비밀번호").grid(row=8, column=2, sticky="w", padx=(12, 8), pady=4)
        self.kma_password_entry = ttk.Entry(accounts, textvariable=self.kma_password_var, show="●")
        self.kma_password_entry.grid(row=8, column=3, sticky="ew", pady=4)

        ttk.Checkbutton(
            accounts,
            text="비밀번호 표시",
            variable=self.show_passwords_var,
            command=self.toggle_password_visibility,
        ).grid(row=9, column=0, columnspan=2, sticky="w", padx=(22, 0), pady=(8, 0))
        ttk.Label(accounts, text="인증정보는 저장하지 않습니다.").grid(
            row=9, column=2, columnspan=2, sticky="e", pady=(8, 0)
        )

        ttk.Separator(accounts).grid(row=10, column=0, columnspan=4, sticky="ew", pady=9)
        ttk.Checkbutton(
            accounts,
            text="기상청 강우 통합(레이더 관측 + 0~6시간 초단기 + 6~12시간 단기예보)",
            variable=self.use_radar_observation_var,
            command=self.update_account_states,
        ).grid(row=11, column=0, columnspan=4, sticky="w", pady=(0, 5))
        ttk.Label(accounts, text="공공데이터포털 인증키").grid(
            row=12, column=0, sticky="w", padx=(22, 8), pady=4
        )
        self.data_service_key_entry = ttk.Entry(
            accounts, textvariable=self.data_service_key_var, show="●"
        )
        self.data_service_key_entry.grid(
            row=12, column=1, columnspan=3, sticky="ew", pady=4
        )
        ttk.Label(
            accounts,
            text="단기예보 조회서비스도 별도 활용신청해야 합니다. 1시간 예보를 10분 추정값으로 배분합니다.",
        ).grid(row=13, column=0, columnspan=4, sticky="w", padx=(22, 0), pady=(0, 4))

        options = ttk.Frame(outer)
        options.grid(row=2, column=0, sticky="ew", pady=12)
        ttk.Checkbutton(options, text="브라우저 화면 표시", variable=self.headed_var).pack(side="left")
        ttk.Checkbutton(options, text="기존 정상 파일도 다시 받기", variable=self.overwrite_var).pack(
            side="left", padx=(18, 0)
        )
        ttk.Checkbutton(
            options,
            text="학습용 가공자료 생성",
            variable=self.use_processed_training_var,
        ).pack(side="left", padx=(18, 0))

        log_frame = ttk.LabelFrame(outer, text="실행 로그", padding=8)
        log_frame.grid(row=3, column=0, sticky="nsew")
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)
        self.log = ScrolledText(log_frame, height=13, wrap="word", state="disabled", font=("Consolas", 9))
        self.log.grid(row=0, column=0, sticky="nsew")

        footer = ttk.Frame(outer)
        footer.grid(row=4, column=0, sticky="ew", pady=(12, 0))
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=self.status_var).grid(row=0, column=0, sticky="w")
        self.progress = ttk.Progressbar(footer, mode="indeterminate", length=120)
        self.progress.grid(row=0, column=1, padx=12)
        self.stop_button = ttk.Button(footer, text="중지", command=self.stop_download, state="disabled")
        self.stop_button.grid(row=0, column=2, padx=(0, 8))
        self.run_button = ttk.Button(footer, text="다운로드 시작", command=self.start_download)
        self.run_button.grid(row=0, column=3)

        self.start_var.trace_add("write", self.on_start_month_changed)
        self.update_months_mode()
        self.update_account_states()
        root.after(self.POLL_INTERVAL_MS, self.poll_messages)

    def on_start_month_changed(self, *_args) -> None:
        if self.auto_months_var.get():
            self.recalculate_months()

    def recalculate_months(self) -> None:
        try:
            months = month_count_through_current(self.start_var.get().strip())
        except ValueError:
            # 사용자가 시작 월을 입력하는 중에는 경고창을 띄우지 않는다.
            return
        self.months_var.set(str(months))

    def update_months_mode(self) -> None:
        automatic = self.auto_months_var.get()
        self.months_spinbox.configure(state="disabled" if automatic else "normal")
        if automatic:
            self.recalculate_months()

    def choose_output(self) -> None:
        from tkinter import filedialog

        selected = filedialog.askdirectory(initialdir=self.output_var.get() or str(DEFAULT_OUTPUT))
        if selected:
            self.output_var.set(selected)

    def update_account_states(self) -> None:
        wrms_state = "normal" if self.use_wrms_var.get() else "disabled"
        kma_state = (
            "normal"
            if (
                self.use_weather_warning_var.get()
                or self.use_typhoon_forecast_var.get()
                or self.use_short_term_forecast_var.get()
            )
            else "disabled"
        )
        self.wrms_username_entry.configure(state=wrms_state)
        self.wrms_password_entry.configure(state=wrms_state)
        self.kma_username_entry.configure(state=kma_state)
        self.kma_password_entry.configure(state=kma_state)
        radar_state = "normal" if self.use_radar_observation_var.get() else "disabled"
        self.data_service_key_entry.configure(state=radar_state)

    def toggle_password_visibility(self) -> None:
        mask = "" if self.show_passwords_var.get() else "●"
        self.wrms_password_entry.configure(show=mask)
        self.kma_password_entry.configure(show=mask)
        self.data_service_key_entry.configure(show=mask)

    def read_settings(self) -> DownloadSettings:
        if self.auto_months_var.get():
            months = month_count_through_current(self.start_var.get().strip())
            self.months_var.set(str(months))
        else:
            try:
                months = int(self.months_var.get().strip())
            except ValueError as exc:
                raise ValueError("개월 수는 숫자로 입력하세요.") from exc
        return DownloadSettings(
            start=self.start_var.get().strip(),
            months=months,
            output=Path(self.output_var.get().strip()),
            use_wrms=self.use_wrms_var.get(),
            use_geumriver=self.use_geumriver_var.get(),
            use_weather_warning=self.use_weather_warning_var.get(),
            use_typhoon_forecast=self.use_typhoon_forecast_var.get(),
            use_short_term_forecast=self.use_short_term_forecast_var.get(),
            use_radar_observation=self.use_radar_observation_var.get(),
            use_processed_training=self.use_processed_training_var.get(),
            wrms_username=self.wrms_username_var.get().strip(),
            wrms_password=self.wrms_password_var.get(),
            kma_username=self.kma_username_var.get().strip(),
            kma_password=self.kma_password_var.get(),
            data_service_key=self.data_service_key_var.get().strip(),
            headed=self.headed_var.get(),
            overwrite=self.overwrite_var.get(),
        )

    def start_download(self) -> None:
        from tkinter import messagebox

        if self.process is not None:
            return
        try:
            settings = self.read_settings()
            validate_settings(settings)
        except ValueError as exc:
            messagebox.showerror("입력 확인", str(exc), parent=self.root)
            return

        self.clear_log()
        self.append_log(f"저장 폴더: {settings.output}\n")
        self.append_log("다운로드를 시작합니다. 자료가 많으면 오래 걸릴 수 있습니다.\n\n")
        self.run_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.status_var.set("다운로드 중… 창을 닫지 말고 기다려 주세요.")
        self.progress.start(10)

        thread = threading.Thread(target=self.run_worker, args=(settings,), daemon=True)
        thread.start()

    def run_worker(self, settings: DownloadSettings) -> None:
        try:
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self.process = subprocess.Popen(
                build_command(settings),
                cwd=PROJECT_ROOT,
                env=build_environment(settings),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creation_flags,
            )
            assert self.process.stdout is not None
            for line in self.process.stdout:
                self.message_queue.put(("log", line))
            return_code = self.process.wait()
            self.message_queue.put(("done", return_code))
        except Exception as exc:
            self.message_queue.put(("error", str(exc)))

    def stop_download(self) -> None:
        if self.process is None or self.process.poll() is not None:
            return
        self.status_var.set("중지하는 중…")
        self.append_log("\n사용자가 중지를 요청했습니다.\n")
        self.stop_button.configure(state="disabled")
        try:
            self.process.terminate()
        except OSError:
            pass

    def poll_messages(self) -> None:
        from tkinter import messagebox

        try:
            while True:
                kind, payload = self.message_queue.get_nowait()
                if kind == "log":
                    self.append_log(str(payload))
                elif kind == "done":
                    self.finish_run(int(payload))
                elif kind == "error":
                    self.finish_run(-1)
                    messagebox.showerror("실행 오류", str(payload), parent=self.root)
        except queue.Empty:
            pass
        if not self.closing:
            self.root.after(self.POLL_INTERVAL_MS, self.poll_messages)

    def finish_run(self, return_code: int) -> None:
        self.process = None
        self.progress.stop()
        self.run_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        if return_code == 0:
            self.status_var.set("완료되었습니다.")
            self.append_log("\n모든 작업이 완료되었습니다.\n")
        elif return_code in {-15, 1} and "중지하는 중" in self.status_var.get():
            self.status_var.set("사용자가 중지했습니다.")
        else:
            self.status_var.set(f"오류로 종료되었습니다. (종료 코드 {return_code})")

    def append_log(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")

    def clear_log(self) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def on_close(self) -> None:
        from tkinter import messagebox

        if self.process is not None and self.process.poll() is None:
            if not messagebox.askyesno(
                "다운로드 중",
                "다운로드가 진행 중입니다. 중지하고 창을 닫을까요?",
                parent=self.root,
            ):
                return
            try:
                self.process.terminate()
            except OSError:
                pass
        self.closing = True
        self.root.destroy()


def main() -> int:
    try:
        import tkinter as tk
        from tkinter import messagebox
    except ImportError:
        print("Tkinter를 사용할 수 없습니다. Tk를 포함한 Python을 설치하세요.", file=sys.stderr)
        return 2

    root = tk.Tk()
    try:
        DownloaderApp(root)
        root.mainloop()
    except Exception as exc:
        messagebox.showerror("프로그램 오류", str(exc), parent=root)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
