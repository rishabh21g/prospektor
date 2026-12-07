import { TablePageLoading } from '@/components/shell/page-loading'

/* The first 200 rows are read on the server: the wait is shaped like the table, not like a text page. */
export default function LeadsLoading() {
  return <TablePageLoading />
}
