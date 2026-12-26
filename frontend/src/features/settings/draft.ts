/** 下書きとサーバーの値の突き合わせ。サーバーの値が新しくなったとき、利用者が触っていない欄（base のまま）だけを上書きする。 */
export const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
const isObject = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);

export function mergeDraft<T>(base: T, draft: T, next: T): T {
  if (same(base, draft)) return next;
  if (isObject(base) && isObject(draft) && isObject(next)) return Object.fromEntries(Object.keys(next).map((k) => [k, mergeDraft(base[k], draft[k], next[k])])) as T;
  return draft;
}
