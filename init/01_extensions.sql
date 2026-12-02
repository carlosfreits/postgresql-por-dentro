-- Ferramentas para olhar por dentro (seção 12 da aula)
CREATE EXTENSION IF NOT EXISTS pageinspect;  -- heap_page_items, bt_page_items, page_header
CREATE EXTENSION IF NOT EXISTS pgstattuple;  -- bloat, pgstatginindex
