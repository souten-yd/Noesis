import { PageHeader } from "../components/ui";
import { NewsSettings } from "../features/news/NewsSettings";
import { AttentionCard, ExpertCard, ShellCard } from "../features/ui/ShellSettings";

/** 設定。いちばん上に要対応、次に表示（移動の仕方・テーマ）、あとは分野・取得先・更新・OpenRouter の鍵・AI・好み・アーカイブ・待ち受け。 */
export default function SettingsPage() {
  return (
    <div className="nh-page mx-auto max-w-3xl space-y-4 p-3 md:p-6">
      <PageHeader title="設定" />
      <AttentionCard />
      <ShellCard />
      <NewsSettings />
      <ExpertCard />
    </div>
  );
}
