import React, { useMemo, useState } from 'react';
import type { StyleProp, ViewInstance, ViewStyle } from 'react-native';
import { Image, Pressable, StyleSheet, Text, View } from 'react-native';
import { AlertOctagon, ChartNoAxesColumnIncreasing, CheckCircle2, ChevronDown, ChevronRight, Database,
  Info, Package, ScanLine, ShieldCheck } from 'lucide-react-native';
import { AnalysisResponse } from '../types';
import { useFontScale } from '../contexts/FontScaleContext';
import { formatAbsoluteTime, getDataFreshness } from '../utils/dataFreshness';
import { formatNutritionValue, getResultPresentation } from '../utils/resultPresentation';
import NutritionHealthBar from './NutritionHealthBar';
import AdditiveCategorySummary from './AdditiveCategorySummary';
import { DetailButton, ScreenHeader, reportColors as C, ui } from './reportUi';

export type IngredientTab = 'all' | 'additives' | 'unmatched';

interface Props {
  result: AnalysisResponse;
  photoUri?: string;
  isDemo?: boolean;
  timing?: { totalMs: number; cloudMs: number | null; cached: boolean; details?: string; uploadMode?: 'json' | 'multipart' } | null;
  matchedAllergens: string[];
  generalWarnings: string[];
  allergenGuideRef?: React.Ref<ViewInstance>;
  allergenGuideStyle?: StyleProp<ViewStyle>;
  additionalWarnings?: React.ReactNode;
  onBack: () => void;
  onScanNext: () => void;
  onNutrition: () => void;
  onIngredients: (tab: IngredientTab) => void;
  onHistory?: () => void;
}

export default function ResultOverview({ result, photoUri, isDemo = false, timing, matchedAllergens, generalWarnings,
  allergenGuideRef, allergenGuideStyle, additionalWarnings, onBack, onScanNext, onNutrition, onIngredients, onHistory }: Props) {
  const { fontScale } = useFontScale();
  const s = useMemo(() => styles(fontScale), [fontScale]);
  const model = getResultPresentation(result);
  const freshness = getDataFreshness(result);
  const [info, setInfo] = useState(false);
  const [showTiming, setShowTiming] = useState(false);
  const [showCategories, setShowCategories] = useState(false);
  const [imageFailed, setImageFailed] = useState(false);
  const manufacturer = result.product_info?.manufacturer?.trim();
  const facts = [
    { key: 'energy', label: '熱量', reasons: ['熱量'], value: model.nutrition.calories, unit: 'kcal' },
    { key: 'sugars', label: '糖分', reasons: ['糖', '糖分', '總糖'], value: model.nutrition.sugar, unit: 'g' },
    { key: 'salt', label: '鈉', reasons: ['鈉', '鹽'], value: model.nutrition.sodium, unit: 'mg' },
  ];
  return <View style={s.stack}>
    <ScreenHeader title="分析結果" onBack={onBack} />
    {isDemo && <View style={s.notice}><Info size={17} color="#A46D14" /><Text style={s.noticeText}>示範資料・僅供介面預覽，非本次食品的實際分析。</Text></View>}
    <View style={[ui.card, s.card, s.product]}>
      {photoUri && !imageFailed
        ? <Image source={{ uri: photoUri }} style={s.photo} accessibilityLabel="本次掃描的食品標示" onError={() => setImageFailed(true)} />
        : <View style={[s.photo, s.photoPlaceholder]}><Package size={30} color="#8BABA0" strokeWidth={1.5} /></View>}
      <View style={s.productMain}>
        <Text style={s.productName}>{result.product_info?.name || '未辨識到品名'}</Text>
        {!!manufacturer && <Text style={s.company}>{manufacturer}</Text>}
        <View style={s.productMeta}>
          <View style={[s.status, freshness.warning && s.staleStatus]}>
            <CheckCircle2 size={13} color={freshness.warning ? '#A46D14' : C.green} strokeWidth={2} />
            <Text style={[s.statusText, freshness.warning && { color: '#A46D14' }]}>{freshness.warning ? '快取待更新' : (result.cached || timing?.cached) ? '快取結果' : '分析完成'}</Text>
          </View>
          <Text style={s.timestamp}>{formatAbsoluteTime(result.processed_at) ?? '更新時間不明'}</Text>
          {!isDemo && timing && <Pressable style={s.timingToggle} onPress={() => setShowTiming(!showTiming)}
            accessibilityRole="button" accessibilityState={{ expanded: showTiming }} accessibilityLabel="本次耗時詳情">
            <Text style={s.statusText}>{(timing.totalMs / 1000).toFixed(1)} 秒</Text><ChevronDown size={13} color={C.green} />
          </Pressable>}
        </View>
        {showTiming && !isDemo && timing && <View>
          <Text style={s.timingNote}>包含圖片上傳與等待回傳{timing.cloudMs != null ? `・雲端處理 ${(timing.cloudMs / 1000).toFixed(1)} 秒` : ''}</Text>
          {timing.uploadMode && <Text style={s.timingNote}>圖片傳輸：{timing.uploadMode === 'multipart' ? '二進位上傳' : 'JSON 上傳'}</Text>}
          {!!timing.details && <Text style={s.timingNote}>{timing.details}</Text>}
        </View>}
      </View>
    </View>
    {!!freshness.warning && <View style={s.notice}><Info size={17} color="#A46D14" /><Text style={s.noticeText}>{freshness.warning}</Text></View>}
    {matchedAllergens.length > 0 && <View ref={allergenGuideRef} collapsable={false} style={[s.allergy, allergenGuideStyle]} accessibilityRole="alert">
      <AlertOctagon size={20} color="#B4232D" strokeWidth={2} />
      <View style={s.allergyContent}>
        <Text style={s.allergyTitle}>過敏原警示</Text>
        <Text style={s.allergyBody}>{matchedAllergens.join('、')}<Text style={s.allergyNote}>・請確認包裝標示</Text></Text>
      </View>
    </View>}
    <View style={[ui.card, s.card]}>
      <View style={ui.row}>
        <ChartNoAxesColumnIncreasing size={19} color={C.green} strokeWidth={2.2} />
        <Text style={s.title}>營養評估</Text>
        <Pressable style={s.infoButton} onPress={() => setInfo(!info)} accessibilityRole="button" accessibilityLabel="營養評估說明" aria-expanded={info} accessibilityState={{ expanded: info }}><Info size={17} color={C.muted} /></Pressable>
      </View>
      {info && <Text style={s.help}>橫條依食品類別的 Nutri-Score 結果標示營養表現，越靠右越好。數值卡紅色表示主要扣分，黃色表示其他扣分。完整計分請見營養明細。</Text>}
      {result.nutrition_assessment?.status === 'unavailable' && <View style={s.notice}>
        <Info size={17} color="#A46D14" />
        <Text style={s.noticeText}>{result.nutrition_assessment.message}</Text>
      </View>}
      {result.nutrition_assessment?.status !== 'unavailable' && <View style={s.nutrition}>
        <NutritionHealthBar level={model.healthLevel} />
      </View>}
      <Text style={s.basis}>每 100 公克／100 毫升</Text>
      <View style={s.factRow}>{facts.map(({ key, label, reasons, value, unit }) => {
        const displayValue = value == null && result.nutrition_assessment ? '未取得' : formatNutritionValue(value);
        const displayUnit = typeof value === 'number' && Number.isFinite(value) ? ` ${unit}` : '';
        const penalty = model.penalties.find(item => item.key ? item.key === key : reasons.includes(item.reason.trim()));
        const isMajor = penalty && penalty.points === model.leadingPenalty?.points;
        const penaltyLabel = isMajor ? '，主要扣分' : penalty ? '，有扣分' : '';
        return <View key={key} style={[s.fact, isMajor ? s.factMajor : penalty && s.factPenalty]}
          accessible accessibilityLabel={`${label} ${displayValue}${displayUnit}${penaltyLabel}`}>
          <Text style={s.factLabel}>{label}</Text>
          <Text style={s.factValue}>{displayValue}<Text style={s.factUnit}>{displayUnit}</Text></Text>
        </View>;
      })}</View>
      <Pressable onPress={onNutrition} accessibilityRole="button" style={s.link}>
        <Text style={s.linkText}>{result.nutrition_assessment ? '查看營養資料' : '營養明細'}</Text><ChevronRight size={16} color={C.green} />
      </Pressable>
    </View>
    <View style={[ui.card, s.card]}>
      <View style={ui.row}><Database size={19} color={C.green} strokeWidth={1.8} /><Text style={s.title}>成分分析</Text></View>
      <View style={s.statRow}>{[
        { title: '成分', count: model.ingredients.length, key: 'all' as const },
        { title: '添加物', count: model.additives.length, key: 'additives' as const },
        { title: '其他成分', count: model.unmatched.length, key: 'unmatched' as const },
      ].map(({ title, count, key }) => <Pressable key={key} onPress={() => onIngredients(key)} accessibilityRole="button" accessibilityLabel={`查看${count}項${title}`} style={({ pressed }) => [s.stat, pressed && { opacity: 0.65 }]}>
        <Text style={s.statName}>{title} <Text style={s.statCount}>{count}</Text></Text>
      </Pressable>)}</View>
      {model.ingredients.length === 0 && <Text style={s.timingNote}>尚未辨識到成分，請確認照片中的標示是否清楚。</Text>}
      {model.ingredients.length > 0 && <Pressable style={s.link} onPress={() => setShowCategories(!showCategories)}
        accessibilityRole="button" accessibilityState={{ expanded: showCategories }}>
        <Text style={s.linkText}>添加物功能分類</Text><ChevronDown size={16} color={C.green} />
      </Pressable>}
    </View>
    {showCategories && <AdditiveCategorySummary ingredients={model.ingredients} onDetails={() => onIngredients(model.additives.length ? 'additives' : 'all')} />}
    {(generalWarnings.length > 0 || (allergenGuideRef && matchedAllergens.length === 0)) && <View
      ref={matchedAllergens.length === 0 ? allergenGuideRef : undefined}
      collapsable={false}
      style={[s.packageWarnings, matchedAllergens.length === 0 && allergenGuideStyle]}
    >
      <View style={ui.row}><ShieldCheck size={17} color="#85704D" /><Text style={s.warningTitle}>包裝標示提醒</Text></View>
      {generalWarnings.length === 0 && <Text style={s.warningText}>這份結果沒有列出過敏原資訊，請查看包裝標示。</Text>}
      {generalWarnings.map((warning, i) => <Text key={i} style={s.warningText}>{warning}</Text>)}
    </View>}
    {additionalWarnings}
    {!!onHistory && <DetailButton title="查看廠商食安事件" onPress={onHistory} />}
    <View style={s.notice}><Info size={18} color="#9F6A2B" /><Text style={s.noticeText}>本報告依食品標示與資料庫產生，僅供資訊參考。</Text></View>
    <Pressable onPress={onScanNext} accessibilityRole="button" style={({ pressed }) => [s.scanNext, pressed && { opacity: 0.8 }]}><ScanLine size={24} color="#FFFFFF" strokeWidth={1.8} /><Text style={s.scanNextText}>掃描下一項產品</Text></Pressable>
  </View>;
}

const styles = (scale: number) => StyleSheet.create({
  stack: { gap: 8 },
  card: { padding: 11, borderRadius: 13 },
  timingToggle: { flexDirection: 'row', alignItems: 'center', gap: 3, minHeight: 24 },
  timingNote: { fontSize: 11 * scale, lineHeight: 17 * scale, color: C.muted },
  product: { flexDirection: 'row', gap: 10, alignItems: 'flex-start' },
  photo: { width: 54, height: 58, borderRadius: 9, backgroundColor: '#EDF3EF' },
  photoPlaceholder: { alignItems: 'center', justifyContent: 'center' },
  productMain: { flex: 1, minWidth: 0, gap: 2 }, productName: { color: C.text, fontWeight: '800', fontSize: 17 * scale, lineHeight: 22 * scale },
  company: { color: C.muted, fontSize: 12 * scale, lineHeight: 17 * scale }, productMeta: { flexDirection: 'row', flexWrap: 'wrap', gap: 5, alignItems: 'center' },
  status: { flexDirection: 'row', alignItems: 'center', gap: 4, backgroundColor: C.mint, paddingHorizontal: 7, paddingVertical: 4, borderRadius: 8 },
  staleStatus: { backgroundColor: '#FFF3D9' }, statusText: { color: C.green, fontWeight: '700', fontSize: 11 * scale }, timestamp: { color: C.muted, fontSize: 11 * scale },
  allergy: { flexDirection: 'row', alignItems: 'flex-start', backgroundColor: '#FFF0F1', padding: 10, gap: 8, borderRadius: 12, borderWidth: 1, borderColor: '#F0AFB4' },
  allergyContent: { flex: 1, minWidth: 0 },
  allergyTitle: { color: '#A61B27', fontSize: 14 * scale, fontWeight: '800' },
  allergyBody: { color: '#8B1722', fontSize: 13 * scale, lineHeight: 18 * scale, fontWeight: '700' },
  allergyNote: { fontWeight: '400' },
  title: { color: C.text, fontWeight: '800', fontSize: 16 * scale, flex: 1 }, infoButton: { padding: 5 },
  help: { fontSize: 12 * scale, lineHeight: 18 * scale, color: C.muted, marginTop: 5 }, nutrition: { marginTop: 4 },
  basis: { color: C.muted, fontSize: 11 * scale, marginTop: 6, marginBottom: 4 }, factRow: { flexDirection: 'row', gap: 5 },
  fact: { flex: 1, minWidth: 0, alignItems: 'center', paddingVertical: 5, paddingHorizontal: 6, borderRadius: 7, backgroundColor: '#F4F7F5' },
  factMajor: { backgroundColor: '#FFD9DE' },
  factPenalty: { backgroundColor: '#FFF0B8' },
  factLabel: { fontSize: 12 * scale, color: '#50595F', textAlign: 'center' }, factValue: { textAlign: 'center', fontSize: 14 * scale, color: C.text, fontWeight: '800', fontVariant: ['tabular-nums'] }, factUnit: { fontSize: 11 * scale, fontWeight: '400', color: '#62686B' },
  statRow: { flexDirection: 'row', gap: 5, marginTop: 6 },
  stat: { flex: 1, minWidth: 0, minHeight: 44, borderRadius: 8, backgroundColor: '#E9F7F0', alignItems: 'center', justifyContent: 'center', paddingHorizontal: 4, paddingVertical: 4 },
  statCount: { fontWeight: '800', fontVariant: ['tabular-nums'] }, statName: { color: '#176845', fontSize: 13 * scale, textAlign: 'center' },
  link: { minHeight: 42, flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: 6, paddingVertical: 6 },
  linkText: { flexShrink: 1, color: '#176845', fontSize: 13 * scale, fontWeight: '700' },
  notice: { flexDirection: 'row', alignItems: 'flex-start', gap: 9, backgroundColor: '#FFFBEE', borderWidth: 1, borderColor: '#F4D78C', borderRadius: 12, padding: 11 }, noticeText: { flex: 1, color: '#8C623A', fontSize: 12 * scale, lineHeight: 19 * scale },
  packageWarnings: { backgroundColor: '#F2F5F2', padding: 13, gap: 7, borderRadius: 12 }, warningTitle: { color: '#72644F', fontSize: 13 * scale, fontWeight: '700' }, warningText: { color: '#777568', fontSize: 12 * scale, lineHeight: 20 * scale },
  scanNext: { minHeight: 51, borderRadius: 16, backgroundColor: C.teal, alignItems: 'center', justifyContent: 'center', flexDirection: 'row', gap: 10, marginBottom: 10 }, scanNextText: { fontSize: 17 * scale, fontWeight: '800', color: '#FFFFFF' },
});
