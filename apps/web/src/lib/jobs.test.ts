import {expect, test} from 'bun:test';
import {jobsPath} from './jobs';

test('jobsPath sets only the filters given', () => {
  expect(jobsPath({})).toBe('/jobs?limit=50');
  expect(jobsPath({status: 'failed', kind: 'export', cursor: '01x'})).toBe('/jobs?limit=50&status=failed&kind=export&cursor=01x');
});

