export function displayName(user) {
  const nick = user.profile.nickname.trim();
  return nick.length > 0 ? nick : user.email;
}
