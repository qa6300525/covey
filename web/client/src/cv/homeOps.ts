/** 主目录文件的设置操作和失败的说法（从 HomeDoc.tsx 搬出来，T1171；主目录文档和历史对比共用）。 */
import { useQueryClient } from '@tanstack/react-query';
import type { HomeFiles } from '@shared/api.interface';
import { fetchHomeFiles } from '@client/src/api/workbench';
import { HOME_FILES_KEY, newOpId } from '@client/src/hooks/use-workbench';
import { sendOp, type OpResult } from './sendOp';
import { opWords } from './opWords';

/** 发一个设置操作，等回执和回执后的取数，再取一次主目录文件条目：结果（result.op 是这次的）和磁盘上现在的样子 */
export async function homeOp(qc: ReturnType<typeof useQueryClient>, payload: Record<string, unknown>): Promise<{ r: OpResult; files: HomeFiles | null; op: string }> {
  const op: string = newOpId();
  const r: OpResult = await sendOp({ op_id: op, kind: 'settings', payload }, qc);
  if (r.settled) await r.settled;
  let files: HomeFiles | null = null;
  try {
    const got = await qc.fetchQuery({ queryKey: HOME_FILES_KEY, queryFn: fetchHomeFiles, staleTime: 0 });
    files = got?.data ?? null;
  } catch {
    files = null;
  }
  return { r, files, op };
}

export const failWords = (r: OpResult): string => (r.phase === 'unsent' ? opWords('unsent', r.message) : r.phase === 'timeout' ? opWords('timeout') : opWords('failed', r.message));
