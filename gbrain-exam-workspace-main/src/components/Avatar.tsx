import { useState } from 'react';
import { avatarUrl } from '../../shared/profile';
export function Avatar({ name, avatar, size = 'normal' }: { name: string; avatar?: string; size?: 'normal' | 'small' }) {
  const url = avatarUrl(avatar);
  // Key the image state by URL so a refreshed profile can recover from a previous failure.
  return <AvatarImage key={url} name={name} url={url} size={size}/>;
}
function AvatarImage({ name, url, size }: { name: string; url: string; size: 'normal' | 'small' }) {
  const [failed, setFailed] = useState(false);
  return <span className={`avatar user-avatar ${size === 'small' ? 'small-avatar' : ''}`} title={name}>
    {url && !failed ? <img src={url} alt={`${name}的头像`} referrerPolicy="no-referrer" decoding="async" onError={() => setFailed(true)}/> : <span className="avatar-initials" role="img" aria-label={`${name}的姓名头像`}>{Array.from(name.trim()).slice(-2).join('') || '人'}</span>}
  </span>;
}
