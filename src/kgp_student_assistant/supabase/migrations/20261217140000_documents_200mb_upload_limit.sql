-- Raise the Library document and shared-resource limits from 20 MiB to 200 MiB.
-- Keep this in a new migration because the original migration may already be applied.

alter table public.documents
  drop constraint if exists documents_file_size_check,
  add constraint documents_file_size_200mb_check
    check (file_size > 0 and file_size <= 209715200);

alter table public.resources
  drop constraint if exists resources_file_size_check,
  add constraint resources_file_size_200mb_check
    check (file_size > 0 and file_size <= 209715200);

update storage.buckets
set file_size_limit = 209715200
where id in ('personal-documents', 'shared-resources');
