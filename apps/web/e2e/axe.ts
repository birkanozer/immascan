import AxeBuilder from '@axe-core/playwright';
import {expect, type Page} from '@playwright/test';

/** No axe violations (WCAG 2.x A/AA rules) on the page as it is now. */
export async function expectAccessible(page: Page) {
  const {violations} = await new AxeBuilder({page}).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).analyze();
  expect(
    violations.map((v) => `${page.url()} ${v.id}: ${v.help} (${v.nodes.slice(0, 3).map((n) => n.target.join(' ')).join('; ')})`),
  ).toEqual([]);
}
