/** 问题选项的“推荐”标（T1253）：认法只有一份，来自 core/look.py 的 RECOMMENDED_MARK（look.gen.ts 由 look.json 生成），
 * 卡片、答案统计和网页同一个口径：“（推荐）”“(Recommended)”算，“不推荐……”不算。 */
import { RECOMMENDED_MARK } from './look.gen';

/** 选项的字里有推荐标 */
export const isRecommended = (label: string): boolean => RECOMMENDED_MARK.test(label);

/** 去掉推荐标和它前面的空白后给人看的字；去完是空的就原样给 */
export const withoutRecommended = (label: string): string =>
  label.replace(new RegExp(`\\s*${RECOMMENDED_MARK.source}`, `g${RECOMMENDED_MARK.flags}`), '').trim() || label;
