"""
CSV 매핑 검증 — LLM(제미나이)은 가짜로 대체, 네트워크 0.

계약: map_file(원본 bytes, 파일명) → Trade 스키마 DataFrame.
LLM은 매핑표만 만들고 변환은 코드가 한다 — 여기서 고정하는 것은 (1) 매핑표가
올바를 때 변환·기본값·비거래 행 버림이 정확한가, (2) 매핑표가 엉터리일 때
저장 전에 MappingError로 막히는가.
"""

import io
import json

import pandas as pd
import pytest

from pipeline import csv_mapper
from pipeline.csv_mapper import (
    MappingError,
    apply_mapping,
    get_mapping,
    map_file,
    validate,
)

@pytest.fixture(autouse=True)
def _no_retry_sleep(monkeypatch):
    """재시도 대기를 기록만 하고 실제로는 안 기다린다."""
    slept = []
    monkeypatch.setattr(csv_mapper, "_sleep", slept.append)
    return slept

def fake_llm(monkeypatch, responses: list):
    """_call_llm을 대체 — 호출 순서대로 responses를 반환(Exception이면 raise)."""
    calls = []

    def _fake(prompt: str) -> str:
        idx = min(len(calls), len(responses) - 1)
        calls.append(prompt)
        r = responses[idx]
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(csv_mapper, "_call_llm", _fake)
    return calls


def j(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


# ─ 픽스처 1: 컬럼명만 다른 단순 CSV ─

CSV_SIMPLE = (
    "매매일자,종목,구분,수량,단가,거래대금\n"
    "2026-01-05,삼성전자,매수,10,60000,600000\n"
    "2026-01-07,카카오,매도,5,45000,225000\n"
).encode("utf-8")

MAP_SIMPLE = {
    "header_row": 0,
    "columns": {"매매일자": "거래일자", "종목": "종목명", "구분": "거래구분",
                "수량": "거래수량", "단가": "거래단가", "거래대금": "거래금액"},
    "date_format": "%Y-%m-%d",
}
VALUES_SIMPLE = {"매수": "매수", "매도": "매도"}


def test_simple_rename_and_defaults(monkeypatch):
    fake_llm(monkeypatch, [j(MAP_SIMPLE), j(VALUES_SIMPLE)])
    out = map_file(CSV_SIMPLE, "kiwoom.csv")

    assert list(out.columns) == csv_mapper.FIELDS_ALL
    assert len(out) == 2
    assert out.loc[0, "거래일자"] == pd.Timestamp("2026-01-05")
    assert out.loc[0, "종목명"] == "삼성전자"
    assert out.loc[0, "거래구분"] == "매수"
    assert out.loc[0, "거래수량"] == 10
    assert out.loc[0, "거래단가"] == 60000
    assert out.loc[0, "거래금액"] == 600000
    # 파일에 없는 필드의 기본값
    assert (out["수수료"] == 0).all() and (out["거래세"] == 0).all()
    assert (out["정산금액"] == out["거래금액"]).all()


# ─ 픽스처 2: 머리말 + 빈 줄 + 슬래시 날짜 + cp949 인코딩 ─

CSV_PREAMBLE = (
    "계좌번호: 123-45-678900\n"
    "조회기간: 2026.01.01 ~ 2026.03.31\n"
    "\n"
    "체결일자,종목명,매매구분,체결수량,체결단가\n"
    "2026/01/05,현대차,현금매수,3,200000\n"
    "2026/02/10,현대차,현금매도,3,210000\n"
).encode("cp949")

MAP_PREAMBLE = {
    "header_row": 3,  # 빈 줄 포함 물리적 줄 번호 — LLM이 보는 원문 기준
    "columns": {"체결일자": "거래일자", "종목명": "종목명", "매매구분": "거래구분",
                "체결수량": "거래수량", "체결단가": "거래단가"},
    "date_format": "%Y/%m/%d",
}


def test_preamble_blank_line_and_cp949(monkeypatch):
    fake_llm(monkeypatch, [
        j(MAP_PREAMBLE),
        j({"현금매수": "매수", "현금매도": "매도"}),
    ])
    out = map_file(CSV_PREAMBLE, "samsung.csv")

    assert len(out) == 2
    assert out.loc[0, "거래일자"] == pd.Timestamp("2026-01-05")
    assert list(out["거래구분"]) == ["매수", "매도"]
    assert out.loc[1, "거래단가"] == 210000
    # 거래금액 미제공 → 수량×단가
    assert out.loc[0, "거래금액"] == 3 * 200000


# ─ 픽스처 3: 입출금 행 + 콤마 수량 ─

CSV_DEPOSIT = (
    '거래일,종목명,거래유형,거래수량,거래단가,수수료\n'
    '2026-03-02,NAVER,매수,"1,000",180000,150\n'
    '2026-03-05,,은행이체입금,,,\n'
    '2026-03-09,NAVER,매도,"1,000",190000,150\n'
).encode("utf-8")

MAP_DEPOSIT = {
    "header_row": 0,
    "columns": {"거래일": "거래일자", "종목명": "종목명", "거래유형": "거래구분",
                "거래수량": "거래수량", "거래단가": "거래단가", "수수료": "수수료"},
    "date_format": None,
}


def test_nontrade_rows_dropped_and_commas_parsed(monkeypatch):
    calls = fake_llm(monkeypatch, [
        j(MAP_DEPOSIT),
        j({"매수": "매수", "매도": "매도", "은행이체입금": None}),
    ])
    out = map_file(CSV_DEPOSIT, "mirae.csv")

    assert len(out) == 2  # 입금 행은 버려짐
    assert (out["종목명"] == "NAVER").all()
    assert (out["거래수량"] == 1000).all()  # "1,000" → 1000
    assert (out["수수료"] == 150).all()
    # 패스 2 프롬프트에는 전체 고유값이 들어감
    assert "은행이체입금" in calls[1]


# ─ LLM에 나가는 내용의 경계 ─

def test_llm_sees_only_head_lines(monkeypatch):
    """패스 1에 파일 앞 HEAD_LINES줄만 나감 — 원거래 전체 미전송 보증."""
    many_rows = "매매일자,종목,구분,수량,단가,거래대금\n" + "\n".join(
        f"2026-01-{d:02d},종목{d},매수,1,1000,1000" for d in range(1, 28)
    )
    fake_calls = fake_llm(monkeypatch, [j(MAP_SIMPLE), j({"매수": "매수"})])
    map_file(many_rows.encode("utf-8"), "big.csv")

    head_prompt = fake_calls[0]
    assert "종목14" in head_prompt      # 15줄째(헤더+14행)까지는 보임
    assert "종목15" not in head_prompt  # 그 뒤는 안 나감
    assert "종목27" not in head_prompt


# ─ 개인정보 마스킹 — LLM에 나가는 head에서 식별자 값만 가려지는가 ─

def test_mask_pii_hides_identifiers_keeps_structure():
    head = (
        "계좌번호: 123-45-678900  예금주: 홍길동\n"
        "연락처: 010-1234-5678  이메일: hong@test.com  주민번호 900101-1234567\n"
        "예수금: 5,000,000  잔고 12345678901\n"
        "체결일자,종목명,매매구분,체결수량,체결단가,예수금\n"
        "2026/01/05,현대차,현금매수,3,200000,100000\n"
    )
    out = csv_mapper._mask_pii(head)
    for pii in ("123-45-678900", "홍길동", "010-1234-5678", "hong@test.com",
                "900101-1234567", "5,000,000", "12345678901"):
        assert pii not in out
    # 구조는 유지 — 키워드·헤더 줄·데이터 행은 그대로 (컬럼명 "예수금" 포함)
    assert "계좌번호:" in out and "예수금:" in out
    assert "체결일자,종목명,매매구분,체결수량,체결단가,예수금" in out
    # 예수금 열 값은 헤더 아래 열 규칙으로 가려지고 나머지 칸은 원형
    assert "2026/01/05,현대차,현금매수,3,200000,[가림]" in out


def test_mask_pii_hides_values_under_header_keyword():
    """키워드가 헤더 칸, 값이 아래 줄인 표 형식 — 같은 줄 규칙·10자리 규칙 둘 다 못 잡던 구멍."""
    head = (
        "성명,계좌번호\n"
        "테스트이름,12345678\n"
        "\n"
        "체결일자,종목명,매매구분,체결수량,체결단가,계좌번호\n"
        "2026/01/05,현대차,현금매수,3,200000,12345678\n"
        "2026/01/06,기아,현금매도,2,100000,12345678\n"
    )
    out = csv_mapper._mask_pii(head)
    assert "테스트이름" not in out and "12345678" not in out
    assert out.splitlines()[0] == "성명,계좌번호"                       # 헤더 줄 유지
    assert "체결일자,종목명,매매구분,체결수량,체결단가,계좌번호" in out    # 거래 표 헤더 유지
    assert "2026/01/05,현대차,현금매수,3,200000,[가림]" in out           # 다른 열은 원형


def test_mask_pii_preserves_dates():
    text = "2026-01-05\n2026/01/05\n2026.1.5\n20260105\n체결 20260105 종가"
    assert csv_mapper._mask_pii(text) == text


def test_llm_prompt_is_masked(monkeypatch):
    """전송 직전 프롬프트 기준 검증 — 계좌 요약이 붙은 실제 흐름."""
    fake_calls = fake_llm(monkeypatch, [
        j(MAP_PREAMBLE), j({"현금매수": "매수", "현금매도": "매도"})])
    map_file(CSV_PREAMBLE, "samsung.csv")
    head_prompt = fake_calls[0]
    assert "123-45-678900" not in head_prompt   # 계좌번호 가림
    assert "계좌번호:" in head_prompt            # 키워드(구조)는 남음
    assert "2026/01/05" in head_prompt           # 날짜 샘플은 원형


# ─ 매핑표가 엉터리일 때 — 저장 전에 막히는가 ─

def test_mapping_missing_required_field(monkeypatch):
    bad = {**MAP_SIMPLE,
           "columns": {k: v for k, v in MAP_SIMPLE["columns"].items()
                       if v != "거래수량"}}
    fake_llm(monkeypatch, [j(bad)])
    with pytest.raises(MappingError, match="필수 필드"):
        get_mapping("아무 텍스트")


def test_mapping_duplicate_target(monkeypatch):
    bad = {**MAP_SIMPLE,
           "columns": {**MAP_SIMPLE["columns"], "단가2": "거래단가"}}
    fake_llm(monkeypatch, [j(bad)])
    with pytest.raises(MappingError, match="중복"):
        get_mapping("아무 텍스트")


def test_mapping_unknown_target_field(monkeypatch):
    bad = {**MAP_SIMPLE, "columns": {**MAP_SIMPLE["columns"], "비고": "메모"}}
    fake_llm(monkeypatch, [j(bad)])
    with pytest.raises(MappingError, match="모르는"):
        get_mapping("아무 텍스트")


def test_wrong_date_mapping_caught_by_validate():
    """날짜 필드에 금액 컬럼을 매핑한 엉터리 매핑표 — 날짜 파싱 실패로 차단.

    (단가 같은 순수 숫자 컬럼은 pandas가 타임스탬프로도 읽을 수 있어, 숫자가
    아닌 값이 섞인 컬럼을 날짜에 잘못 매핑한 경우로 검증한다.)
    """
    df = pd.read_csv(io.BytesIO(CSV_SIMPLE))
    wrong = {"header_row": 0, "date_format": None,
             "columns": {"구분": "거래일자",       # 매수/매도를 날짜로 (오매핑)
                         "종목": "종목명", "매매일자": "거래구분",
                         "수량": "거래수량", "단가": "거래단가"}}
    value_map = {"2026-01-05": "매수", "2026-01-07": "매도"}
    out, dropped = apply_mapping(df, wrong, value_map)
    with pytest.raises(MappingError, match="날짜 파싱 실패"):
        validate(out, len(df), dropped)


def test_fractional_quantity_rejected_by_validate():
    """수량 0.5는 양수 검사는 통과하지만 저장 시 int()로 0이 된다 — 검증에서 거부."""
    df = pd.read_csv(io.BytesIO(CSV_SIMPLE.replace(b",10,60000,", b",0.5,60000,")))
    out, dropped = apply_mapping(df, MAP_SIMPLE, VALUES_SIMPLE)
    with pytest.raises(MappingError, match="소수 값"):
        validate(out, len(df), dropped)


def test_unknown_kind_value_rejected():
    df = pd.read_csv(io.BytesIO(CSV_SIMPLE))
    with pytest.raises(MappingError, match="없는 값"):
        apply_mapping(df, MAP_SIMPLE, {"매수": "매수"})  # "매도" 누락


def test_value_mapping_must_cover_all(monkeypatch):
    fake_llm(monkeypatch, [j({"매수": "매수"})])  # "매도" 빠뜨림
    with pytest.raises(MappingError, match="누락"):
        csv_mapper.get_value_mapping(["매수", "매도"])


def test_row_count_invariant():
    df = pd.read_csv(io.BytesIO(CSV_SIMPLE))
    out, dropped = apply_mapping(df, MAP_SIMPLE, VALUES_SIMPLE)
    with pytest.raises(MappingError, match="행 수 불일치"):
        validate(out, len(df) + 1, dropped)  # 원본이 1행 더 많았다고 가정


def test_all_rows_nontrade_is_error(monkeypatch):
    """전 행이 입출금이면 빈 결과 — 저장 대신 실패."""
    csv = (
        "거래일,종목명,거래유형,거래수량,거래단가\n"
        "2026-03-05,,입금,,\n"
    ).encode("utf-8")
    fake_llm(monkeypatch, [
        j({**MAP_DEPOSIT, "columns": {k: v for k, v in MAP_DEPOSIT["columns"].items()
                                      if k != "수수료"}}),
        j({"입금": None}),
    ])
    with pytest.raises(MappingError, match="빈 데이터"):
        map_file(csv, "empty.csv")


# ─ LLM 호출 실패 정책 ─

def test_llm_retry_once_then_success(monkeypatch):
    fake_llm(monkeypatch, [RuntimeError("일시 오류"), j(MAP_SIMPLE),
                           j(VALUES_SIMPLE)])
    out = map_file(CSV_SIMPLE, "retry.csv")
    assert len(out) == 2


def test_llm_two_failures_is_mapping_error(monkeypatch):
    fake_llm(monkeypatch, [RuntimeError("죽음"), RuntimeError("또 죽음")])
    with pytest.raises(MappingError, match="LLM"):
        map_file(CSV_SIMPLE, "dead.csv")

def test_llm_503_twice_then_success_with_backoff(monkeypatch, _no_retry_sleep):
    """503이 두 번 나도 대기 후 세 번째에 성공하면 정상 처리."""
    fake_llm(monkeypatch, [RuntimeError("503 UNAVAILABLE"),
                           RuntimeError("503 UNAVAILABLE"),
                           j(MAP_SIMPLE), j(VALUES_SIMPLE)])
    out = map_file(CSV_SIMPLE, "busy.csv")
    assert len(out) == 2
    assert _no_retry_sleep == [1, 2]

def test_markdown_fenced_json_accepted(monkeypatch):
    """LLM이 ```json 펜스로 감싸 답해도 파싱된다."""
    fenced = "```json\n" + j(MAP_SIMPLE) + "\n```"
    fake_llm(monkeypatch, [fenced, j(VALUES_SIMPLE)])
    out = map_file(CSV_SIMPLE, "fenced.csv")
    assert len(out) == 2


# ─ HTML 위장 엑셀 (키움 등 국내 증권사 .xls 내보내기의 실제 형식) ─

HTML_XLS = """
<html><body><table>
<tr><td colspan="4">[키움증권]주식 거래내역</td></tr>
<tr><td>거래일자</td><td>종목명</td><td>거래구분</td><td>거래수량</td><td>거래단가</td></tr>
<tr><td>2025.08.20</td><td>삼성전자</td><td>배당금입금</td><td></td><td>0</td></tr>
<tr><td>2025.09.01</td><td>삼성전자</td><td>매수</td><td>10</td><td>70,000</td></tr>
<tr><td>2025.09.15</td><td>삼성전자</td><td>매도</td><td>10</td><td>75,000</td></tr>
</table></body></html>
""".encode("utf-8")

MAP_HTML = {
    "header_row": 1,  # 0행은 제목(colspan)
    "columns": {"거래일자": "거래일자", "종목명": "종목명", "거래구분": "거래구분",
                "거래수량": "거래수량", "거래단가": "거래단가"},
    "date_format": "%Y.%m.%d",
}


def test_html_disguised_as_xls(monkeypatch):
    """확장자는 .xls지만 내용이 HTML인 파일 — 내용 기반 판별로 표 추출."""
    fake_llm(monkeypatch, [
        j(MAP_HTML),
        j({"배당금입금": None, "매수": "매수", "매도": "매도"}),
    ])
    out = map_file(HTML_XLS, "거래내역.xls")

    assert len(out) == 2  # 배당 행은 버려짐
    assert list(out["거래구분"]) == ["매수", "매도"]
    assert out.loc[0, "거래일자"] == pd.Timestamp("2025-09-01")
    assert out.loc[1, "거래단가"] == 75000
    assert out.loc[1, "거래금액"] == 10 * 75000


# ─ 엑셀 ─

def test_excel_roundtrip(monkeypatch, tmp_path):
    df = pd.DataFrame({
        "매매일자": ["2026-01-05", "2026-01-07"],
        "종목": ["삼성전자", "카카오"],
        "구분": ["매수", "매도"],
        "수량": [10, 5],
        "단가": [60000, 45000],
        "거래대금": [600000, 225000],
    })
    path = tmp_path / "trades.xlsx"
    df.to_excel(path, index=False)

    fake_llm(monkeypatch, [j(MAP_SIMPLE), j(VALUES_SIMPLE)])
    out = map_file(path.read_bytes(), "trades.xlsx")
    assert len(out) == 2
    assert out.loc[1, "종목명"] == "카카오"
    assert out.loc[1, "거래금액"] == 225000


# ─ 순서 정리: 저장 순서가 곧 시간순 (같은 날은 데이터 순서) ─

MAP_ORDER = {
    "header_row": 0,
    "columns": {"일자": "거래일자", "종목": "종목명", "구분": "거래구분",
                "수량": "거래수량", "단가": "거래단가", "금액": "거래금액",
                "거래세": "거래세"},
    "date_format": "%Y-%m-%d",
}


def _order_csv(rows):
    body = "일자,종목,구분,수량,단가,금액,거래세\n" + "".join(
        f"{d},{n},{k},{q},{p},{q * p},{t}\n" for d, n, k, q, p, t in rows)
    return body.encode("utf-8")


def test_newest_first_file_reversed_to_chronological(monkeypatch):
    """최신순 파일 → 통째로 뒤집어 오래된 순. 같은 날 안도 뒤집혀 실제 순서
    (9시 매수 → 14시 매도)가 된다 — 안 뒤집으면 매도가 먼저 처리된다."""
    fake_llm(monkeypatch, [j(MAP_ORDER), j(VALUES_SIMPLE)])
    raw = _order_csv([
        ("2026-01-07", "카카오", "매도", 5, 45000, 0),
        ("2026-01-05", "삼성전자", "매도", 10, 61000, 0),   # 같은 날 14시
        ("2026-01-05", "삼성전자", "매수", 10, 60000, 0),   # 같은 날 9시
    ])
    out = map_file(raw, "newest_first.csv")
    assert list(out["거래일자"].dt.day) == [5, 5, 7]
    assert list(out["거래구분"][:2]) == ["매수", "매도"]


def test_chronological_file_kept_and_ties_preserved(monkeypatch):
    """오래된 순 파일은 그대로 — 같은 날 30건도 파일 순서 보존(안정 정렬)."""
    fake_llm(monkeypatch, [j(MAP_ORDER), j(VALUES_SIMPLE)])
    rows = [("2026-01-05", f"종목{i:02d}", "매수", 1, 1000 + i, 0) for i in range(30)]
    rows.append(("2026-01-06", "종목99", "매도", 1, 2000, 0))
    out = map_file(_order_csv(rows), "chrono.csv")
    assert list(out["종목명"][:30]) == [f"종목{i:02d}" for i in range(30)]
    assert out["종목명"].iloc[-1] == "종목99"


def test_mixed_order_file_sorted_by_date_ties_kept(monkeypatch):
    """방향 불명(종목별 정렬 등) — 날짜 정렬만, 같은 날은 파일 순서."""
    fake_llm(monkeypatch, [j(MAP_ORDER), j(VALUES_SIMPLE)])
    raw = _order_csv([
        ("2026-01-05", "A", "매수", 1, 100, 0),
        ("2026-01-09", "A", "매도", 1, 110, 0),
        ("2026-01-05", "B", "매수", 1, 200, 0),
        ("2026-01-12", "B", "매도", 1, 210, 0),
    ])
    out = map_file(raw, "by_stock.csv")
    assert list(out["종목명"]) == ["A", "B", "A", "B"]
    assert list(out["거래일자"].dt.day) == [5, 5, 9, 12]


def test_blank_or_dash_fee_defaults_to_zero():
    """거래세 칸이 '-'/빈칸 → 0 (전에는 NaN으로 남아 저장 int()에서 job이 멈췄다).
    정산금액 칸이 비면 거래금액."""
    df = pd.DataFrame({
        "일자": ["2026-01-05", "2026-01-06"], "종목": ["A", "A"],
        "구분": ["매수", "매도"], "수량": ["1", "1"], "단가": ["100", "110"],
        "금액": ["100", "110"], "세": ["-", ""], "정산": ["", "109"],
    })
    mapping = {"header_row": 0, "date_format": "%Y-%m-%d",
               "columns": {"일자": "거래일자", "종목": "종목명", "구분": "거래구분",
                           "수량": "거래수량", "단가": "거래단가", "금액": "거래금액",
                           "세": "거래세", "정산": "정산금액"}}
    out, _ = apply_mapping(df, mapping, VALUES_SIMPLE)
    assert list(out["거래세"]) == [0, 0]
    assert list(out["수수료"]) == [0, 0]
    assert list(out["정산금액"]) == [100, 109]


# ─ LLM 장애 시 표준 양식 대체 ─

CSV_STANDARD = (
    "﻿거래일자,종목명,거래구분,거래수량,거래단가,거래금액,수수료,거래세,정산금액\n"
    "2026-11-24,셀트리온,매수,8,207000,1656000,248,0,-1656248\n"
    "2026-11-26,셀트리온,매도,8,216500,1732000,260,3118,1728622\n"
).encode("utf-8")


def test_llm_dead_standard_header_falls_back(monkeypatch):
    """LLM이 두 번 다 죽어도 헤더·값이 이미 표준이면 코드가 직접 매핑한다."""
    fake_llm(monkeypatch, [RuntimeError("죽음")])
    out = map_file(CSV_STANDARD, "standard.csv")
    assert len(out) == 2
    assert list(out["거래구분"]) == ["매수", "매도"]
    assert out.loc[1, "거래세"] == 3118


def test_llm_dead_nonstandard_values_still_error(monkeypatch):
    """헤더는 표준이어도 거래구분 값이 표준이 아니면 대체하지 않고 실패."""
    raw = CSV_STANDARD.decode("utf-8").replace(",매수,", ",현금매수,").encode("utf-8")
    fake_llm(monkeypatch, [RuntimeError("죽음")])
    with pytest.raises(MappingError, match="LLM"):
        map_file(raw, "standard_odd_values.csv")


def test_llm_ok_standard_header_uses_llm(monkeypatch):
    """LLM이 살아 있으면 대체 경로를 쓰지 않는다(호출 2회 그대로)."""
    calls = fake_llm(monkeypatch, [
        j({"header_row": 0,
           "columns": {c: c for c in csv_mapper.FIELDS_ALL},
           "date_format": "%Y-%m-%d"}),
        j({"매수": "매수", "매도": "매도"}),
    ])
    out = map_file(CSV_STANDARD, "standard.csv")
    assert len(out) == 2
    assert len(calls) == 2


# ─ <thead> 머리글 + 두 줄 양식 (한투·신한) / 단가 열 없는 양식 (미래에셋) ─

HTML_TWO_LINE = """
<html><body><table>
<thead>
<tr><th colspan="5">(단위: 원)</th></tr>
<tr><th>거래일</th><th>종목명</th><th>거래수량</th><th>거래금액</th><th>수수료</th></tr>
<tr><th>거래종류</th><th>잔고번호</th><th>거래단가</th><th>정산금액</th><th>거래세</th></tr>
</thead>
<tbody>
<tr><td>2026.04.02</td><td>리센스메디컬</td><td>1</td><td>37,650</td><td>75</td></tr>
<tr><td>코스닥주식매도</td><td></td><td>37,650</td><td>37,575</td><td>0</td></tr>
<tr><td>2026.03.31</td><td></td><td>0</td><td>25,575</td><td>0</td></tr>
<tr><td>오픈뱅킹이체출금</td><td></td><td>0</td><td>25,575</td><td>0</td></tr>
<tr><td>2026.03.27</td><td>한패스</td><td>2</td><td>89,300</td><td>89</td></tr>
<tr><td>코스닥주식매수</td><td></td><td>44,650</td><td>89,389</td><td>0</td></tr>
</tbody></table></body></html>
""".encode("utf-8")


def test_two_line_layout_unfolded_and_header_restored(monkeypatch):
    """머리글 두 줄·기록 두 줄 양식 → LLM은 '머리글 한 줄 + 기록 한 줄' 격자를 본다."""
    from pipeline.csv_mapper import _read_head
    head = _read_head(HTML_TWO_LINE, "한투.xls")
    lines = head.splitlines()
    assert lines[0].startswith("거래일,종목명,거래수량,거래금액,수수료,거래종류,잔고번호,거래단가")
    assert len(lines) == 1 + 3  # 머리글 1 + 기록 3 (여섯 줄이 셋으로)

    calls = fake_llm(monkeypatch, [
        j({"header_row": 0,
           "columns": {"거래일": "거래일자", "종목명": "종목명", "거래종류": "거래구분",
                       "거래수량": "거래수량", "거래단가": "거래단가", "거래금액": "거래금액",
                       "수수료": "수수료", "거래세": "거래세", "정산금액": "정산금액"},
           "date_format": "%Y.%m.%d"}),
        j({"코스닥주식매도": "매도", "오픈뱅킹이체출금": None, "코스닥주식매수": "매수"}),
    ])
    out = map_file(HTML_TWO_LINE, "한투.xls")
    assert list(out["거래구분"]) == ["매수", "매도"]  # 시간순
    assert out.loc[0, "종목명"] == "한패스" and out.loc[0, "거래단가"] == 44650
    assert out.loc[1, "거래금액"] == 37650 and out.loc[1, "정산금액"] == 37575


CSV_NO_PRICE = (
    "거래일자,거래종류,종목명,거래수량,거래금액,수수료\n"
    "2026.09.02,주식매수,삼성전자,10,698000,104\n"
    "2026.09.15,주식매도,삼성전자,10,712000,106\n"
).encode("utf-8")


def test_missing_unit_price_derived_from_amount(monkeypatch):
    """단가 열이 없는 양식 — 거래금액/거래수량으로 채운다."""
    fake_llm(monkeypatch, [
        j({"header_row": 0,
           "columns": {"거래일자": "거래일자", "거래종류": "거래구분", "종목명": "종목명",
                       "거래수량": "거래수량", "거래금액": "거래금액", "수수료": "수수료"},
           "date_format": "%Y.%m.%d"}),
        j({"주식매수": "매수", "주식매도": "매도"}),
    ])
    out = map_file(CSV_NO_PRICE, "mirae.csv")
    assert list(out["거래단가"]) == [69800, 71200]


def test_missing_unit_price_without_amount_still_required(monkeypatch):
    fake_llm(monkeypatch, [
        j({"header_row": 0,
           "columns": {"거래일자": "거래일자", "거래종류": "거래구분", "종목명": "종목명",
                       "거래수량": "거래수량"},
           "date_format": "%Y.%m.%d"}),
    ])
    with pytest.raises(MappingError, match="필수 필드"):
        map_file(CSV_NO_PRICE, "mirae.csv")
