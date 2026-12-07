import { TablePageLoading } from '@/components/shell/page-loading'

/* The search and its first rows are read on the server: the wait is shaped like the table. */
export default function SearchLoading() {
  return <TablePageLoading rows={8} />
}
