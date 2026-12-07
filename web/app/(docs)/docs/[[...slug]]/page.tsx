import type { Metadata } from 'next'
import { notFound } from 'next/navigation'
import { DocsBody, DocsDescription, DocsPage, DocsTitle } from 'fumadocs-ui/layouts/docs/page'
import defaultMdxComponents, { createRelativeLink } from 'fumadocs-ui/mdx'
import { OpenAPIPage } from '@/components/docs/api-page'
import { source } from '@/lib/docs/source'

type Props = { params: Promise<{ slug?: string[] }> }

export default async function DocsRoute({ params }: Props) {
  const page = source.getPage((await params).slug)
  if (!page) notFound()

  if (page.type === 'openapi') {
    return (
      <DocsPage full>
        <DocsTitle>{page.data.title}</DocsTitle>
        <DocsBody>
          <OpenAPIPage {...page.data.getOpenAPIPageProps()} />
        </DocsBody>
      </DocsPage>
    )
  }

  const Body = page.data.body
  return (
    <DocsPage toc={page.data.toc} full={page.data.full}>
      {page.data.title ? <DocsTitle>{page.data.title}</DocsTitle> : null}
      {page.data.description ? <DocsDescription>{page.data.description}</DocsDescription> : null}
      <DocsBody>
        <Body components={{ ...defaultMdxComponents, a: createRelativeLink(source, page) }} />
      </DocsBody>
    </DocsPage>
  )
}

export function generateStaticParams() {
  return source.generateParams()
}

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const page = source.getPage((await params).slug)
  if (!page) notFound()
  return { title: page.data.title ?? page.slugs.at(-1) ?? 'Prospektor', description: page.data.description }
}
