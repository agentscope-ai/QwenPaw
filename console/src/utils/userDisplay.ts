export interface UserDisplayIdentity {
  username?: string | null;
  display_name?: string | null;
}

/** 昵称只用于展示；登录与授权继续使用用户名和用户 ID。 */
export function userDisplayName(user: UserDisplayIdentity, fallback = "用户") {
  return user.display_name?.trim() || user.username?.trim() || fallback;
}

export function userIdentityLabel(
  user: UserDisplayIdentity,
  fallback = "用户",
) {
  const name = userDisplayName(user, fallback);
  const username = user.username?.trim();
  return username && username !== name ? `${name}（${username}）` : name;
}
