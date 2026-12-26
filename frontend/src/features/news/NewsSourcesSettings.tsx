import { Toggle } from "../models/formControls";
import { useNewsSources, useSaveNewsSources } from "../../api/news";
import { useToasts } from "../../stores";
import { Card } from "./settingsUi";

/** 取得先の管理 → 取得する種類。種類ごとの入・切（取得先の一覧はページの先頭のタブ）。形の検査はサーバー（app/news/sources.py）がする。 */
export function KindsCard() {
  const { data } = useNewsSources();
  const save = useSaveNewsSources();
  const toast = useToasts((s) => s.show);
  if (!data) return null;
  const config = data.config;
  const persist = (next: typeof config) => save.mutate(next, { onError: (e) => toast(e instanceof Error ? e.message : "保存できませんでした", "error") });
  return (
    <Card id="news-kinds" title="取得する種類" hint={`ニュースのページが集める種類を選びます。有料のものは使いません。${data.reddit_key ? "" : "Reddit は API キーが無いので取得しません。"}`}>
      <div className="grid gap-2 sm:grid-cols-2">
        {Object.entries(data.kinds).map(([kind, label]) => (
          <Toggle key={kind} label={label} value={config.enabled[kind] !== false} disabled={save.isPending}
            onChange={(on) => persist({ ...config, enabled: { ...config.enabled, [kind]: on } })} />
        ))}
        <Toggle label="Hacker News（上位）" value={config.hackernews} disabled={save.isPending} onChange={(on) => persist({ ...config, hackernews: on })} />
        <Toggle label="Hugging Face（話題の GGUF）" value={config.huggingface} disabled={save.isPending} onChange={(on) => persist({ ...config, huggingface: on })} />
      </div>
    </Card>
  );
}
