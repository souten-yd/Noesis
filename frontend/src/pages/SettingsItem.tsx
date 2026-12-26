import { useEffect, useRef, useState } from "react";
import { Link, Navigate, useLocation, useParams } from "react-router-dom";
import { PageHeader } from "../components/ui";
<<<<<<< HEAD
import { GROUPS, ITEMS, MOVED, itemById, itemPath } from "../features/settings/items";
import { useExpertOn } from "../features/ui/useUiPrefs";
import { useMediaQuery } from "../layouts/useShellHooks";

const WIDE = "(min-width: 1280px)";

/** PC の右: この画面の目次（中の区画の見出しを拾う。区画は読み込みのあとに現れるので、増えたら拾い直す）。 */
function useToc(root: React.RefObject<HTMLElement>, on: boolean, key: string) {
  const [toc, setToc] = useState<{ id: string; text: string }[]>([]);
  useEffect(() => {
    const el = root.current;
    if (!on || !el) { setToc([]); return; }
    const scan = () => {
      const next = [...el.querySelectorAll<HTMLElement>("section[aria-labelledby] > h2[id]")].map((h) => ({ id: h.id, text: h.textContent ?? "" }));
      setToc((cur) => (cur.length === next.length && cur.every((c, i) => c.id === next[i].id && c.text === next[i].text) ? cur : next));
    };
    scan();
    const mo = new MutationObserver(scan);
    mo.observe(el, { childList: true, subtree: true });
    return () => mo.disconnect();
  }, [root, on, key]);
  return toc;
}
=======
import { GROUPS, MOVED, itemById } from "../features/settings/items";
import { SaveBar } from "../features/settings/saveBar";
>>>>>>> feat/lux-ui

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
  return <ItemView item={item} groupTitle={group?.title ?? ""} />;
}

function ItemView({ item, groupTitle }: { item: NonNullable<ReturnType<typeof itemById>>; groupTitle: string }) {
  const wide = useMediaQuery(WIDE);
  const expert = useExpertOn();
  const body = useRef<HTMLDivElement>(null);
  const toc = useToc(body, wide, item.id);
  const page = (
    <div ref={body} className="nh-page mx-auto max-w-3xl space-y-4 p-3 md:p-6" data-testid={`setting-page-${item.id}`}>
      <PageHeader title={item.title} back={{ to: "/settings", label: "設定" }}
        lead={item.expert ? `${groupTitle}（エキスパートの項目）` : undefined} titleTestId="setting-title" />
      {item.render?.()}
      <SaveBar />
    </div>
  );
  if (!wide) return page;
  // PC: 左＝分類・中＝設定・右＝目次と近い項目。分類・項目・行き先は一覧と同じ表（items.tsx）から作る（見た目だけ）
  const related = ITEMS.filter((i) => i.group === item.group && i.id !== item.id && (expert || !i.expert));
  return (
    <div className="nh-set" data-testid="settings-desk">
      <nav className="nh-set-nav" aria-label="設定の分類">
        {GROUPS.map((g) => (
          <section key={g.id}>
            <h2 className="lx-eyebrow">{g.title}</h2>
            <ul>{ITEMS.filter((i) => i.group === g.id && (expert || !i.expert || i.id === item.id)).map((i) => (
              <li key={i.id}><Link to={itemPath(i)} aria-current={i.id === item.id ? "page" : undefined}>{i.title}{i.to && <span aria-hidden> ↗</span>}</Link></li>
            ))}</ul>
          </section>
        ))}
      </nav>
      <div className="nh-set-main">{page}</div>
      <aside className="nh-set-aside" aria-label="この画面の目次">
        {toc.length > 0 && <section><h2 className="lx-eyebrow">この画面</h2>
          <ul>{toc.map((t) => <li key={t.id}><button type="button" onClick={() => (document.getElementById(t.id)?.closest("section") ?? document.getElementById(t.id))?.scrollIntoView({ block: "start", behavior: "smooth" })}>{t.text}</button></li>)}</ul></section>}
        {related.length > 0 && <section><h2 className="lx-eyebrow">{groupTitle}のほかの項目</h2>
          <ul>{related.map((i) => <li key={i.id}><Link to={itemPath(i)}>{i.title}{i.hint && <small>{i.hint}</small>}</Link></li>)}</ul></section>}
      </aside>
    </div>
  );
}
