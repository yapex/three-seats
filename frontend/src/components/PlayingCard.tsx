interface PlayingCardProps {
  card?: string | null;
  size?: 'sm' | 'md' | 'lg';
  highlight?: boolean;
}

const SUIT_META: Record<string, { symbol: string; color: string; bg: string }> = {
  s: { symbol: '♠', color: 'text-slate-900', bg: 'border-slate-300' },
  h: { symbol: '♥', color: 'text-red-600', bg: 'border-red-200' },
  d: { symbol: '♦', color: 'text-blue-600', bg: 'border-blue-200' },
  c: { symbol: '♣', color: 'text-emerald-700', bg: 'border-emerald-200' },
};

const RANK_MAP: Record<string, string> = {
  T: '10',
  J: 'J',
  Q: 'Q',
  K: 'K',
  A: 'A',
};

export function PlayingCard({ card, size = 'md', highlight = false }: PlayingCardProps) {
  const dims =
    size === 'sm'
      ? 'w-9 h-12 text-xs rounded-lg'
      : size === 'lg'
        ? 'w-16 h-22 text-xl rounded-xl'
        : 'w-12 h-17 text-base rounded-xl';

  if (!card) {
    return (
      <div
        className={`${dims} inline-flex items-center justify-center bg-gradient-to-br from-emerald-800 to-teal-900 border-2 border-amber-300/60 shadow-sm select-none`}
      >
        <span className="text-amber-300/80 text-xs font-bold">3S</span>
      </div>
    );
  }

  const rankChar = card[0];
  const suitChar = card[1];
  const suit = SUIT_META[suitChar] || SUIT_META.s;
  const rank = RANK_MAP[rankChar] || rankChar;

  return (
    <div
      className={`${dims} inline-flex flex-col items-center justify-between p-1 bg-[#FFFDF9] border-2 ${suit.bg} ${
        highlight ? 'ring-2 ring-amber-400 scale-105' : ''
      } shadow-md select-none transition-transform`}
    >
      <span className={`self-start font-extrabold leading-none ${suit.color}`}>{rank}</span>
      <span className={`leading-none ${size === 'sm' ? 'text-sm' : size === 'lg' ? 'text-2xl' : 'text-lg'} ${suit.color}`}>
        {suit.symbol}
      </span>
    </div>
  );
}
