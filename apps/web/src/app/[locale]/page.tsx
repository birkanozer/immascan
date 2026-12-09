import {Redirect} from '@/components/redirect';

export default async function Index({params}: {params: Promise<{locale: string}>}) {
  const {locale} = await params;
  return <Redirect to={`/${locale}/scan/`} />;
}
