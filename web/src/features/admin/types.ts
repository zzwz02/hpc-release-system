export interface AdminUser {
  username: string;
  role: string;
  auth_source: string;
  display_name: string;
}

export interface AdminUsersResponse {
  users: AdminUser[];
}

export interface AdminSetRoleResponse {
  ok: boolean;
}

export interface AdminClearDbResponse {
  ok: boolean;
  backup: string;
}

export interface AdminDeleteAppResponse {
  ok: boolean;
}
