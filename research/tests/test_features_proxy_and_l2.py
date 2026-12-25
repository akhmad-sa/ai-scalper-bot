"""Tests verifying L2/OI real inputs vs documented fallback proxy flags."""

from scalper_research.backtest.features import BarInput, IncrementalFeatureEngine


def test_proxy_fallback_flags_when_l2_and_oi_missing() -> None:
    eng = IncrementalFeatureEngine()
    bar = BarInput(
        exchange_ts_ms=1_756_684_800_000,
        close_ts_ms=1_756_684_859_999,
        open=100.0,
        high=102.0,
        low=99.0,
        close=101.0,
        volume=10.0,
        taker_buy_volume=8.0,  # taker_sell = 2.0 -> delta = +6.0 -> proxy obi = +0.6
    )
    feat = eng.update(bar)
    assert feat["is_l2_proxy"] == 1.0
    assert feat["is_oi_proxy"] == 1.0
    assert abs(feat["obi"] - 0.6) < 1e-12
    assert feat["oi_pct_change"] == 0.0


def test_real_l2_and_oi_disable_proxy_flags() -> None:
    eng = IncrementalFeatureEngine(oi_lookback=2)
    ts = 1_756_684_800_000
    feats = []
    for i, oi in enumerate((1000.0, 1020.0, 1050.0)):
        feats.append(
            eng.update(
                BarInput(
                    exchange_ts_ms=ts + i * 60_000,
                    close_ts_ms=ts + i * 60_000 + 59_999,
                    open=100.0,
                    high=101.0,
                    low=99.0,
                    close=100.5,
                    volume=10.0,
                    taker_buy_volume=5.0,
                    l2_bid_qty_sum=30.0,
                    l2_ask_qty_sum=10.0,  # real OBI = (30-10)/(30+10) = 0.5
                    open_interest=oi,
                )
            )
        )
    last = feats[-1]
    assert last["is_l2_proxy"] == 0.0
    assert last["is_oi_proxy"] == 0.0
    assert abs(last["obi"] - 0.5) < 1e-12
    assert abs(last["oi_pct_change"] - 0.05) < 1e-12
