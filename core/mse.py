from __future__ import annotations
import pandas as pd
from core.states import MarketState
from core.features import structure_bias, impulse_score, volume_confirmation, compression_score
from core.scoring import MSEFeatures, confidence_from_feats

def classify_state(htf: pd.DataFrame, ltf: pd.DataFrame):
    # HTF признаки
    hb = structure_bias(htf)
    hi = impulse_score(htf, 20)
    hv = volume_confirmation(htf, 20)
    hc = compression_score(htf, 50)
    hfeat = MSEFeatures(hb, hi, hv, hc)
    hconf = confidence_from_feats(hfeat)

    # LTF признаки
    lb = structure_bias(ltf)
    li = impulse_score(ltf, 20)
    lv = volume_confirmation(ltf, 20)
    lc = compression_score(ltf, 50)
    lfeat = MSEFeatures(lb, li, lv, lc)
    lconf = confidence_from_feats(lfeat)

    # Если HTF и LTF конфликтуют — чаще всего это откат (pullback), а не "непонятно"
    if hb == +1 and lb == -1 and li > 1.0:
        return MarketState.PULLBACK_UP, min(hconf, lconf), hfeat, lfeat

    if hb == -1 and lb == +1 and li > 1.0:
        return MarketState.PULLBACK_DOWN, min(hconf, lconf), hfeat, lfeat

    # И только если не похоже на pullback — тогда transition
    if hb != 0 and lb != 0 and hb != lb:
        return MarketState.TRANSITION, min(hconf, lconf), hfeat, lfeat


    # Range: слабая структура + слабый импульс + сжатие
    if hb == 0 and hi < 1.2 and hc < 0.95:
        return MarketState.RANGE, hconf, hfeat, lfeat

    # Trend / Pullback по HTF, уточнение LTF
    if hb == +1:
        if lb == -1 and li > 1.0 and lconf >= 45:
            return MarketState.PULLBACK_UP, min(hconf, lconf), hfeat, lfeat
        return MarketState.TREND_UP, hconf, hfeat, lfeat

    if hb == -1:
        if lb == +1 and li > 1.0 and lconf >= 45:
            return MarketState.PULLBACK_DOWN, min(hconf, lconf), hfeat, lfeat
        return MarketState.TREND_DOWN, hconf, hfeat, lfeat

    # Упрощённая дистрибуция/аккумуляция: импульс был, продолжения нет (низкая уверенность), объём всплесками
    if hi >= 1.3 and hconf < 55 and hv > 1.15:
        # без направления считаем по последнему смещению
        last_move = htf["close"].iloc[-1] - htf["close"].iloc[-10]
        return (MarketState.DISTRIBUTION if last_move > 0 else MarketState.ACCUMULATION), hconf, hfeat, lfeat

    return MarketState.TRANSITION, hconf, hfeat, lfeat
