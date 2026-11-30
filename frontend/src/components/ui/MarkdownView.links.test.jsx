import { render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import MarkdownView from './MarkdownView';

it('links an explicit Markdown destination and leaves a bare path as text', () => {
  const path = '/projects/P/work';
  render(<MarkdownView content={`${path}\n\n[Workbench](${path})`} />);

  expect(screen.getByText(path)).toBeInTheDocument();
  expect(screen.getAllByRole('link')).toHaveLength(1);
  expect(screen.getByRole('link', { name: 'Workbench' })).toHaveAttribute('href', path);
});

it('ends a paragraph at a horizontal rule before a formatted table', () => {
  render(
    <MarkdownView content={'Before\n***\n| Change |\n| --- |\n| **new** and ~~old~~ |'} />,
  );

  expect(screen.getByRole('separator').previousElementSibling).toHaveTextContent(/^Before$/);
  const cell = screen.getByRole('cell');
  expect(cell.querySelector('strong')).toHaveTextContent('new');
  expect(cell.querySelector('del')).toHaveTextContent('old');
});
