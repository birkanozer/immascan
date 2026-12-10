'use client';
import {useSearchParams} from 'next/navigation';
import {Suspense} from 'react';
import {PeopleList} from '@/components/people-list';
import {PersonView} from '@/components/person-view';

export default function Page() {
  return (
    <Suspense>
      <People />
    </Suspense>
  );
}

function People() {
  const id = useSearchParams().get('person');
  return id ? <PersonView id={id} /> : <PeopleList />;
}
