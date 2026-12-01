import React, { useEffect, useState } from 'react';
import { View, Text, StyleSheet } from 'react-native';
import { C } from '../theme/tokens';
import { useAppState } from '../state/AppState';
import type { RuleEffectResponse } from '../api/rules';

// RuleAdviceCard 미리보기와 같은 반올림(정수 %)
const pct = (rate: number) => `${Math.round(rate * 100)}%`;

// 규칙 설정 화면 전용 — 서버(GET /rules/{id}/effect)가 저장된 상태로 켜져 있고 켠 시각(adopted_at)을
// 아는 규칙에만 적용 전후 위반율을 보여준다. 위반율은 적용 전/후 업로드를 각각 합친 값.
//   A: 적용 전·후 업로드가 모두 있음(summary.comparable) → 나란히 비교
//   B: 적용 전 업로드만 있음 → 적용 전 위반율 + 다음 업로드 안내
// 그 밖(꺼짐·저장 전, 켠 시각 모름, 적용 전 업로드 없음, 업로드 없음, 금액 미입력 400, 로딩·에러)은
// 비교 기준이 없거나 아직 모르므로 아무것도 그리지 않는다.
export function RuleEffectBlock({ ruleId }: { ruleId: string }) {
  const { getRuleEffect } = useAppState();
  const [effect, setEffect] = useState<RuleEffectResponse | null>(null);

  useEffect(() => {
    let cancelled = false;
    setEffect(null);
    getRuleEffect(ruleId)
      .then((res) => { if (!cancelled) setEffect(res); })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [ruleId, getRuleEffect]);

  if (!effect || !effect.currently_enabled || !effect.adopted_at) return null;
  const { before, after, comparable } = effect.summary;
  if (before.violation_rate == null) return null;

  if (comparable && after.violation_rate != null) {
    return (
      <View style={styles.box}>
        <Text style={styles.title}>적용 전후 위반율</Text>
        <View style={styles.cmp}>
          <View style={styles.side}>
            <Text style={styles.label}>적용 전</Text>
            <Text style={styles.value}>{pct(before.violation_rate)}</Text>
          </View>
          <Text style={styles.arrow}>→</Text>
          <View style={styles.side}>
            <Text style={styles.label}>적용 후</Text>
            <Text style={[styles.value, { color: C.blue }]}>{pct(after.violation_rate)}</Text>
          </View>
        </View>
        <Text style={styles.caption}>
          적용 전 업로드 {before.n_uploads}회 (거래 {before.n_trades}건){'\n'}
          적용 후 업로드 {after.n_uploads}회 (거래 {after.n_trades}건) 기준
        </Text>
      </View>
    );
  }

  if (before.n_uploads > 0 && after.n_uploads === 0) {
    return (
      <View style={styles.box}>
        <Text style={styles.title}>적용 전후 위반율</Text>
        <Text style={styles.wait}>
          적용 전에는 거래의 <Text style={styles.waitRate}>{pct(before.violation_rate)}</Text>가 이 규칙을 어겼어요. 다음 거래내역을 올리면 비교해 드릴게요.
        </Text>
      </View>
    );
  }

  return null;
}

const styles = StyleSheet.create({
  box: { marginTop: 13, padding: 14, borderRadius: 16, backgroundColor: C.mutedBg },
  title: { fontSize: 13, fontWeight: '600', color: C.navy, marginBottom: 10 },
  cmp: { flexDirection: 'row', alignItems: 'center', gap: 10 },
  side: { flex: 1, minWidth: 0 },
  label: { fontSize: 12, color: C.muted },
  value: { fontSize: 22, fontWeight: '700', color: C.navy, marginTop: 2, fontVariant: ['tabular-nums'] },
  arrow: { fontSize: 18, color: C.muted },
  caption: { fontSize: 12, color: C.muted, lineHeight: 17, marginTop: 10 },
  wait: { fontSize: 13, color: '#5b6478', lineHeight: 19 },
  waitRate: { color: C.blue, fontWeight: '600' },
});
