import { request } from "../request";
import { getApiUrl } from "../config";
import { buildAuthHeaders } from "../authHeaders";

export interface AvatarProfile {
  selected: string | null;
  history: { id: string; mime: string; created_at: string }[];
}
const createAvatarApi = (path: string) => ({
  get: () => request<AvatarProfile>(path),
  select: (image_id: string | null) =>
    request<AvatarProfile>(`${path}/selection`, {
      method: "PUT",
      body: JSON.stringify({ image_id }),
    }),
  upload: (image: Blob) =>
    request<AvatarProfile>(path, {
      method: "POST",
      headers: { "Content-Type": image.type },
      body: image,
    }),
  image: async (id: string) => {
    const response = await fetch(
      getApiUrl(`${path}/${encodeURIComponent(id)}`),
      { headers: buildAuthHeaders() },
    );
    if (!response.ok) throw new Error("Failed to load avatar");
    return response.blob();
  },
});

export const avatarApi = createAvatarApi("/profile/avatars");
export const welcomeAvatarApi = createAvatarApi(
  "/profile/welcome-appearance/avatar",
);
