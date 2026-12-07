import React from 'react';
import { StyleSheet, Text, View } from 'react-native';
import { useFontScale } from '../contexts/FontScaleContext';
import { HEALTH_LEVELS, getResultPresentation } from '../utils/resultPresentation';
import { reportColors as C } from './reportUi';

export default function NutritionHealthBar({ level }: {
  level: ReturnType<typeof getResultPresentation>['healthLevel'];
}) {
  const { fontScale } = useFontScale();
  const label = level?.label ?? '暫無營養評估';

  return <View style={styles.container} accessible accessibilityLabel={`營養評估：${label}`}>
    <Text style={[styles.label, { fontSize: 16 * fontScale }]}>{label}</Text>
    {level && <>
      <View style={styles.track}>
        {HEALTH_LEVELS.map(band => <View key={band.grade} style={styles.band}>
          <View style={[styles.color, { backgroundColor: band.color }]} />
          {band === level && <View style={styles.marker} />}
        </View>)}
      </View>
      <View style={styles.endpoints}>
        <Text style={[styles.endpoint, { fontSize: 12 * fontScale }]}>負擔較高</Text>
        <Text style={[styles.endpoint, { fontSize: 12 * fontScale, textAlign: 'right' }]}>較健康</Text>
      </View>
    </>}
  </View>;
}

const styles = StyleSheet.create({
  container: { gap: 6 },
  label: { color: C.text, fontWeight: '800' },
  track: { flexDirection: 'row', alignItems: 'center', height: 22, borderRadius: 6, overflow: 'hidden' },
  band: { flex: 1, alignItems: 'center', justifyContent: 'center' },
  color: { height: 10, width: '100%' },
  marker: { position: 'absolute', width: 14, height: 20, borderRadius: 5, borderColor: C.text, borderWidth: 2, backgroundColor: '#FFFFFF' },
  endpoints: { flexDirection: 'row', justifyContent: 'space-between', gap: 8 },
  endpoint: { color: C.muted, flexShrink: 1 },
});
