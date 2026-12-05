import { useAuth } from "@/stores/auth"
import { formatMoney } from "./format"

/** `formatMoney` bound to the instance currency from the version endpoint. */
export function useMoney(): (micros: number) => string {
  const currency = useAuth().version?.currency ?? ""
  return (micros) => formatMoney(micros, currency)
}
