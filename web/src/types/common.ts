/** Shared auth, error envelope, and delivery image types. */

export interface User {
  username: string;
  role: string;
  display_name: string;
}

/** GET /api/platform/auth/me */
export interface MeResponse {
  user: User | null;
}

/** GET /api/platform/auth/ldap-status */
export interface LdapStatusResponse {
  enabled: boolean;
  uri: string;
}

/** POST /api/login, POST /api/login/ldap */
export interface LoginResponse {
  ok: boolean;
}

/** POST /api/platform/auth/logout */
export interface LogoutResponse {
  ok: boolean;
}

export interface DeliveryBuild {
  build_key: string;
  build: string;
  os: string;
  arch: string;
  python_label: string;
  pytorch_label: string;
  image_target: string;
  image_pattern?: string;
}

export interface DeliveryImage extends DeliveryBuild {
  reference: string;
  image: string;
  digest: string;
  commit_id?: string;
}

export interface ApiError {
  ok: false;
  error: string;
}

export type ApiErrorBody = ApiError;
