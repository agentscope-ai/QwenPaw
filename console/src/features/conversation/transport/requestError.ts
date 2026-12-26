import { formatApiError } from "../../../api/error";
import { parseErrorDetail } from "../../../utils/error";

/** request() appends the raw response body for structured error handling. */
export function requestErrorMessage(error: unknown): string {
  const fallback =
    error instanceof Error && error.message ? error.message : String(error);
  return formatApiError({ detail: parseErrorDetail(error) }, fallback);
}
