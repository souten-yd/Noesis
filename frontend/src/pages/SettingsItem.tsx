import { useEffect } from "react";
import { Navigate, useLocation, useParams } from "react-router-dom";
import { PageHeader } from "../components/ui";
import { GROUPS, MOVED, itemById } from "../features/settings/items";
import { SaveBar } from "../features/settings/saveBar";

/** 道の # のカードまで送る（前の道・「〜で変える」から来たとき）。カードは読み込みのあとに現れるので、出るまで少し待つ。 */
function useScrollToHash() {
  const { hash } = useLocation();
  useEffect(() => {
    if (!hash) return;
    let tries = 0;
    const id = window.setInterval(() => {
      const el = document.getElementById(hash.slice(1));
      if (el) (el.closest("section") ?? el).scrollIntoView({ block: "start" });
      if (el || ++tries > 30) window.clearInterval(id);
    }, 100);
    return () => window.clearInterval(id);
  }, [hash]);
}

/** 設定の 1 項目の画面（/settings/<項目>）。中身は前のカードをそのまま置く。エキスパートが切でも、道を直接開けば開く（要対応から来るため）。
 *  エキスパートの項目だけ、そのことを見出しに添える。知らない項目は一覧へ。 */
export default function SettingsItemPage() {
  const id = useParams().item;
  useScrollToHash();
  if (id && MOVED[id]) return <Navigate to={MOVED[id]} replace />;
  const item = itemById(id);
  if (!item) return <Navigate to="/settings" replace />;
  const group = GROUPS.find((g) => g.id === item.group);
  return (
    <div className="nh-page mx-auto max-w-3xl space-y-4 p-3 md:p-6" data-testid={`setting-page-${item.id}`}>
      <PageHeader title={item.title} back={{ to: "/settings", label: "設定" }}
        lead={item.expert ? `${group?.title ?? ""}（エキスパートの項目）` : undefined} titleTestId="setting-title" />
      {item.render?.()}
      <SaveBar />
    </div>
  );
}
