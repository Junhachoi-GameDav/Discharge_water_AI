import {normalizeSpillway} from '@/lib/spillway-snapshot';
import {runtimeConfig} from '@/lib/runtime-config';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { type DashboardData } from '@/lib/data';

export const runtime = 'nodejs';

const csvCell = (value: string | number | null | undefined) => {
  const text = value == null ? '' : String(value);
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
};

export async function GET(request: Request) {
  const mode = new URL(request.url).searchParams.get('mode');
  if (mode !== 'source') {
    return Response.json({error:'유효한 내보내기 모드를 선택해 주세요.'},{status:400});
  }
  try {
    const data: DashboardData = await normalizeSpillway(JSON.parse(await readFile(runtimeConfig().snapshot,'utf8')));
    if (!data.models || !['waterLevel','rainfall','release'].every(key => {
      const model = data.models[key as keyof typeof data.models];
      return model && Array.isArray(model.points) && typeof model.unit === 'string';
    })) throw new Error('Invalid model data');
    const rows = [['model','time','actual','predicted','unit'].join(',')];
    for (const [key, model] of Object.entries(data.models)) {
      for (const point of model.points) {
        rows.push([key, point.time, point.actual, point.predicted, model.unit].map(csvCell).join(','));
      }
    }
    return new Response('\ufeff' + rows.join('\r\n'), {
      headers: {
        'Content-Type':'text/csv; charset=utf-8',
        'Content-Disposition':`attachment; filename="reservoir-model-${mode}.csv"`,
        'Cache-Control':'no-store',
      },
    });
  } catch {
    return Response.json({error:'모델 데이터를 불러오지 못해 CSV를 내보낼 수 없습니다. 잠시 후 다시 시도해 주세요.'},{status:503});
  }
}
