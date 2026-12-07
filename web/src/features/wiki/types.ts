export interface WikiArticleSummary {
  id: string;
  title: string;
  pinned: boolean;
  created_by: string;
  created_at: string;
  updated_by: string;
  updated_at: string;
  deleted: boolean;
  excerpt: string;
}

export interface WikiArticle {
  id: string;
  title: string;
  body_md: string;
  pinned: boolean;
  created_by: string;
  created_at: string;
  updated_by: string;
  updated_at: string;
  deleted: boolean;
}

export interface WikiArticlesResponse {
  articles: WikiArticleSummary[];
}

export interface WikiArticleResponse {
  article: WikiArticle;
}

export interface WikiSaveResponse {
  ok: boolean;
  article: WikiArticle;
}

export interface WikiPinResponse {
  ok: boolean;
  article: WikiArticle;
}

export interface WikiDeleteResponse {
  ok: boolean;
}

export interface WikiImage {
  id: string;
  filename: string;
  content_type: string;
  /** Absolute URL path served by GET /api/platform/wiki/images/{id} */
  url: string;
  created_by: string;
  created_at: string;
}

export interface WikiImageUploadResponse {
  ok: boolean;
  image: WikiImage;
}
