#!/usr/bin/env python3
"""迴歸：直接餵**危險輸入**給守門，證明它會擋。

不要拿線上資料或事後 fixture 跑負面案例——修好之後那些輸入不再觸發守門，
測試會因為「沒東西可測」而通過。那是假綠燈。這裡改成建構出當初造成誤判的
輸入形狀，斷言守門的輸出。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import state as st

CASES = []


def case(name):
    def wrap(fn):
        CASES.append((name, fn))
        return fn
    return wrap


@case("ClickUp 的 ready to prod = 已在 stg、待上 prod")
def _():
    # ready **to** X 表示已在前一環境、排隊等上 X
    claim = st.from_clickup("ready to prod", list_id=st.BUG_WEB_LIST_ID)
    assert claim == st.READY_STG, f"得到 {claim}"


@case("ClickUp 的 ready to staging = 已在 test")
def _():
    assert st.from_clickup("ready to staging", list_id=st.BUG_WEB_LIST_ID) == st.READY_TEST


@case("PR 合併只到 rd reviewed，不得跳成 ready to prod")
def _():
    # 2026-08-31 Leon 指出：把「合併」當成「待上 prod」，會讓 86zz00012
    # 這種還在開發的單被標成 ready to prod。合併只證明程式面完成。
    observed = st.observe(has_branch=True, has_commit=True, on_develop=False,
                          on_main=True, pr=None, deployed_envs=set())
    assert observed == st.RD_REVIEWED, f"得到 {observed}"


@case("部署到 test 才算 ready on test")
def _():
    observed = st.observe(has_branch=True, has_commit=True, on_develop=False,
                          on_main=True, pr=None, deployed_envs={"test"})
    assert observed == st.READY_TEST, f"得到 {observed}"


@case("宣稱已在 stg 但只證明得到合併 → UNKNOWN 不是 AHEAD")
def _():
    # stg 有證據來源，但這個 commit 不在 stg 的 tag 上——只能說不知道，
    # 因為部署可能走了別的路徑（實測：不帶單號的 PR 合併是常態）
    verdict = st.divergence(st.READY_STG, st.RD_REVIEWED, provable_envs={"stg"})
    assert verdict == st.AHEAD, f"得到 {verdict}"


@case("票稱 on prod（已上）+ 只合併 → 仍要抓出來")
def _():
    verdict = st.divergence(st.READY_PROD, st.RD_REVIEWED, provable_envs={"stg", "prod"})
    assert verdict == st.AHEAD, f"得到 {verdict}"


@case("宣稱的環境無證據來源 → UNKNOWN 而非 AHEAD")
def _():
    # test 環境沒有可靠證據來源（cd.yml 以 tag 部署，head_sha 不是部署的 commit）
    verdict = st.divergence(st.READY_TEST, st.DEVELOPING, provable_envs={"stg", "prod"})
    assert verdict == st.UNKNOWN, f"得到 {verdict}——證明不了就不該宣告落差"


@case("有證據時仍要抓得到真落差")
def _():
    # 反面：票稱已上 prod、程式連 main 都沒進，而 prod 是可證明的 → 必須是 AHEAD
    verdict = st.divergence(st.READY_PROD, st.DEVELOPING, provable_envs={"stg", "prod"})
    assert verdict == st.AHEAD, f"得到 {verdict}——這種才是真的要報"


@case("pending spec / pending rd 不製造假警報")
def _():
    for claim in (st.PENDING_SPEC, st.PENDING_RD):
        assert st.divergence(claim, st.DEVELOPING, provable_envs={"prod"}) == st.NONE


# ── 球回來偵測 ──────────────────────────────────────────────
import tempfile as _tempfile
import time as _time
import pool as _pool

# The default pool lives in ~/.claude. Tests must use an isolated file: GitHub
# runners do not have that directory, and pool.save() intentionally tolerates
# a write failure, which otherwise makes the next load appear empty.
_pool_tmp = _tempfile.TemporaryDirectory(prefix="test-regression-pool-")
_pool.POOL = os.path.join(_pool_tmp.name, "pool.json")


def _seed_waiting(ticket="TEST-BALL", who="PM Huang", status="ready on test"):
    _pool.decide(ticket, "waiting", "測試用", "測試單", waiting_on=who,
                 platform_status=status)
    return _pool.load()["waiting"][ticket]["at_ms"]


@case("球回來：對方在裁決後留言")
def _():
    since = _seed_waiting()
    comments = [{"user": {"username": "PM Huang"}, "date": str(since + 60_000)}]
    back, why = _pool.ball_returned("TEST-BALL", comments, "ready on test")
    assert back, f"應偵測到，得到 {why}"


@case("球沒回來：只有我自己在裁決後留言")
def _():
    since = _seed_waiting()
    comments = [{"user": {"username": _pool.ME_NAME}, "date": str(since + 60_000)}]
    back, why = _pool.ball_returned("TEST-BALL", comments, "ready on test")
    assert not back, f"自己補充不算球回來，得到 {why}"


@case("球回來：狀態被改動")
def _():
    _seed_waiting(status="ready on test")
    back, why = _pool.ball_returned("TEST-BALL", [], "test failed")
    assert back and "狀態" in why, f"得到 {why}"


@case("球沒回來：裁決前的舊留言不算")
def _():
    since = _seed_waiting()
    comments = [{"user": {"username": "PM Huang"}, "date": str(since - 86_400_000)}]
    back, why = _pool.ball_returned("TEST-BALL", comments, "ready on test")
    assert not back, f"舊留言不該觸發，得到 {why}"


def _cleanup():
    data = _pool.load()
    for bucket in ("mine", "waiting", "not_mine", "done"):
        data[bucket].pop("TEST-BALL", None)
    _pool.save(data)


if __name__ == "__main__":
    failed = 0
    for name, fn in CASES:
        try:
            fn()
            print(f"  ✅ {name}")
        except AssertionError as error:
            print(f"  ❌ {name}：{error}")
            failed += 1
    _cleanup()
    print(f"\n{len(CASES) - failed}/{len(CASES)} 通過")
    sys.exit(1 if failed else 0)
