import { useEffect, useState } from "react";

/** 打っている間の問い合わせを間引く: 値が ms のあいだ変わらなかったら、その値を返す。空にしたときはすぐ空を返す（結果をすぐ片付ける）。 */
export function useDebounced(value: string, ms = 250): string {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    if (value.trim() === "") { setSettled(value); return; }
    const t = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return value.trim() === "" ? value : settled;
}
