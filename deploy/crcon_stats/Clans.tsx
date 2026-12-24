type Clan = {tag: string; count: number}
export type MatchClans = {allies: Clan[]; axis: Clan[]}

export function Clans({teams}: {teams?: MatchClans}) {
  if (!teams?.allies.length && !teams?.axis.length) {
    return <div className="text-center text-muted-foreground" title="No clan with 16+ identified players on one side">—</div>
  }
  return (
    <div className="dr-clans">
      {(['allies', 'axis'] as const).map(side => (
        <div key={side} className={'dr-side dr-' + side}>
          {teams[side].map(({tag, count}) => (
            <span key={tag} title={`${side === 'allies' ? 'Allies' : 'Axis'} · ${tag} · ${count} players`}>
              <strong>{count}</strong><bdi>{tag}</bdi>
            </span>
          ))}
          {!teams[side].length && <small>—</small>}
        </div>
      ))}
    </div>
  )
}
