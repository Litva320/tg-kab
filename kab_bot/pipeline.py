from __future__ import annotations

from .clock import clock, utc_now

import asyncio
import logging
import hashlib
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Optional

from .classifier import analyze, TERMINAL_TYPES
from .database import Database, stamp
from .models import Candidate, Event, FactType
from .render import render
from .tracking import (REPEAT_WINDOW, inferred_number, latest_source_waves,
                       merge_details, message_waves, record_route)

UTC = timezone.utc
LOG = logging.getLogger('tg_kab')


def _utc(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def scope(key):
    return key.split(':')[1] if key.startswith('hromada:') else key.split(':')[0]


def compatible(left, right):
    return left == right or (scope(left) == scope(right) and
                            (left.startswith('hromada:') or right.startswith('hromada:')))


@dataclass(frozen=True)
class PipelineResult:
    sent: bool = False
    duplicate: bool = False
    stale: bool = False
    text: Optional[str] = None
    queued: int = 0


class Pipeline:
    def __init__(self, database: Database, sender, max_age=timedelta(minutes=10), auto_dispatch=True):
        self.database = database
        self.sender = sender
        self.max_age = max_age
        self.auto_dispatch = auto_dispatch
        self.recipients = tuple(dict.fromkeys(getattr(sender, 'chat_ids', (0,))))
        if self.recipients:
            self.database.reject_removed_recipients(self.recipients)
        self._dispatch_locks = {}
        self.delivery_events = {chat_id: asyncio.Event() for chat_id in self.recipients}

    def _terminal_wave(self, candidate, message):
        # Include closed waves: repeated terminal reports must not close an
        # unrelated older wave just because the correct wave is already closed.
        waves = self.database.recent_waves(candidate.published_at, self.max_age, active=False)
        if candidate.launch_number:
            waves = [(w,t) for w,t in waves if (self.database.details(w['id']) or {}).get('launch_number') == candidate.launch_number]
        if message.reply_to_message_id:
            linked = message_waves(self.database,waves,message.channel,message.reply_to_message_id)
            if len(linked) == 1:
                waves = linked
        if candidate.locations:
            matches = [(w,t) for w,t in waves if any(any(compatible(key, x['location']) for key in candidate.locations) for x in t)]
        else:
            matches = [(w,t) for w,t in waves if self.database.source_observations(w['id'], message.channel)]
            if not matches:
                matches = waves
        if len(matches) != 1:
            return None, 'ambiguous_context' if matches else 'no_context'
        wave, targets = matches[0]
        return (wave,targets), None

    def _accept_one(self, candidate, message, now):
        db = self.database
        terminal = candidate.fact_type in TERMINAL_TYPES
        chosen = None
        waves = db.recent_waves(candidate.published_at, self.max_age, active=False)
        contextual_state = candidate.fact_type == FactType.FALLING and not candidate.locations
        if terminal or contextual_state:
            chosen, reason = self._terminal_wave(candidate, message)
            if reason == 'ambiguous_context':
                return None, reason
            if chosen is None and (not candidate.locations or not candidate.has_kab_term):
                return None, 'no_context'
            if chosen and not candidate.locations:
                detail = db.details(chosen[0]['id']) or {}
                current = detail.get('target_keys') or detail.get('position_keys') or ()
                selected = [x for x in chosen[1] if x['location'] in current] or [x for x in chosen[1] if x['active']] or chosen[1]
                candidate = replace(candidate, locations=tuple(x['location'] for x in selected), location_labels=tuple(x['label'] for x in selected))
            if contextual_state and chosen and not any(x['active'] for x in chosen[1]):
                return None, 'duplicate_closed_wave'
        else:
            active = [(w, t) for w, t in waves if any(x['active'] for x in t)]
            key = candidate.locations[0]
            matches = [(w,t) for w,t in active
                       if any(x['active'] and any(compatible(location,x['location']) for location in candidate.locations) for x in t)]
            if candidate.position_locations and len(matches) > 1:
                positioned = [(w,t) for w,t in matches if (db.details(w['id']) or {}).get('position_keys') == candidate.position_locations]
                if len(positioned) == 1:
                    matches = positioned
            linked = message_waves(db, waves, message.channel, message.message_id)
            replies = message_waves(db, active, message.channel, message.reply_to_message_id)
            if candidate.contextual:
                # A named course alone may describe another weapon. Require a
                # Telegram reply or an explicit KAB clause in this same post.
                linked = linked or replies
                if len(linked) != 1:
                    return None, 'unbound_context'
            if len(linked) == 1:
                chosen = linked[0]
            elif len(replies) == 1:
                chosen = replies[0]
            if candidate.launch_number and chosen:
                detail = db.details(chosen[0]['id'])
                if detail and detail['launch_number'] and detail['launch_number'] != candidate.launch_number:
                    # A reply can announce a new numbered launch.
                    chosen = None
                elif detail and not detail['launch_number'] and candidate.launch_number > 1 and not message.edited:
                    # Separate clauses such as 'Одні КАБи ... Другі пустили'
                    # describe two groups even without the word 'пуск'.
                    chosen = None
            if not chosen and candidate.launch_number:
                numbered = [(w,t) for w,t in waves
                            if (db.details(w['id']) or {}).get('launch_number') == candidate.launch_number
                            and (any(compatible(key,x['location']) for x in t)
                                 or candidate.movement)]
                if len(numbered) == 1:
                    chosen = numbered[0]
                elif len(numbered) > 1:
                    return None, 'ambiguous_launch_number'
            elif not chosen and candidate.fact_type == FactType.REPEAT:
                candidates = []
                for wave, targets in waves:
                    if not any(compatible(key,x['location']) for x in targets):
                        continue
                    observed = db.source_observations(wave['id'],message.channel)
                    cross_source = (not observed and wave['kind'] == 'repeat' and
                                    candidate.published_at-datetime.fromisoformat(wave['published_at']) <= REPEAT_WINDOW)
                    if cross_source:
                        candidates.append((wave,targets))
                if len(candidates) == 1:
                    chosen = candidates[0]
                elif len(candidates) > 1:
                    return None, 'ambiguous_repeat'
            elif not chosen and not candidate.launch_number and matches:
                if len(matches) == 1 or not candidate.movement:
                    chosen = matches[0]
                elif not candidate.count and not candidate.position_locations:
                    return None, 'duplicate_ambiguous_confirmation'
            if not chosen and candidate.movement and candidate.fact_type != FactType.REPEAT and not candidate.launch_number:
                source_waves = latest_source_waves(db, active, message)
                # Cross-source continuation requires an overlapping target or
                # an explicit number/reply. Time alone never joins two places.
                if len(source_waves) == 1:
                    chosen = source_waves[0]

            if not chosen and now > candidate.published_at:
                # Live intake keeps running during history recovery. A report
                # published just before an already received confirmation must
                # not create a second wave merely because it arrived later.
                end = min(now, candidate.published_at + REPEAT_WINDOW)
                newer = [(w,t) for w,t in db.recent_waves(end,REPEAT_WINDOW,active=False)
                         if datetime.fromisoformat(w['published_at']) > candidate.published_at
                         and any(any(compatible(location,x['location']) for location in candidate.locations) for x in t)
                         and (candidate.fact_type != FactType.REPEAT or w['kind'] == 'repeat')
                         and (candidate.fact_type == FactType.REPEAT or w['kind'] != 'repeat' or candidate.launch_number)
                         and (not candidate.launch_number or (db.details(w['id']) or {}).get('launch_number') == candidate.launch_number)]
                if len(newer) == 1:
                    chosen = newer[0]

            if chosen and not any(x['active'] for x in chosen[1]):
                db.observe(chosen[0]['id'],message.channel,message.message_id,candidate.fact_type.value,stamp(candidate.published_at))
                return None, 'duplicate_closed_wave'

        new_wave = chosen is None
        if new_wave:
            wave_id = db.new_wave(candidate.fact_type.value,candidate.published_at)
            targets = []
        else:
            wave_id, targets = chosen[0]['id'],chosen[1]
        key, label = candidate.locations[0], candidate.location_labels[0]
        existing = {x['location'] for x in targets}
        covered = all(location in existing or (location.startswith('hromada:') and any(scope(location)==scope(x) for x in existing))
                      for location in candidate.locations)
        kinds = {r[0] for r in db.connection.execute('SELECT kind FROM notifications WHERE wave_id=?',(wave_id,))}
        upgrade = candidate.fact_type != FactType.THREAT and kinds == {'threat'}
        stage_update = candidate.fact_type == FactType.FALLING and 'falling' not in kinds
        db.observe(wave_id,message.channel,message.message_id,candidate.fact_type.value,stamp(candidate.published_at))
        number = inferred_number(db,waves,candidate,compatible) if new_wave else 0
        detail, changed, older = merge_details(db,wave_id,candidate,targets,number)
        if older:
            return None, 'duplicate_older_update'
        if terminal and covered and candidate.fact_type.value in kinds and not any(x['active'] and any(compatible(location,x['location']) for location in candidate.locations) for x in targets):
            return None, 'duplicate_fact'
        if not terminal and covered and not upgrade and not changed and not stage_update:
            return None, 'duplicate_fact'
        for location, location_label in zip(candidate.locations, candidate.location_labels):
            db.add_target(wave_id,location,location_label,not terminal)
        for position, position_label in zip(candidate.position_locations,candidate.position_labels):
            db.add_target(wave_id,position,position_label,not terminal)
        event = Event(wave_id,key,label,candidate.published_at,not terminal)
        if not terminal:
            record_route(db,wave_id,candidate)
        display_candidate = candidate
        if not new_wave and not terminal and not upgrade and candidate.fact_type in {FactType.LAUNCH, FactType.REPEAT}:
            display_candidate = replace(candidate, fact_type=FactType.DIRECTION, stage='moving' if candidate.movement else '')
        text = render(display_candidate,event,detail)
        # A direction confirmation and a launch paraphrase share the same
        # semantic state. Unknown quantity preserves the last known quantity.
        notice_candidate = replace(candidate, count=detail['count'], count_max=detail['count_max'],
                                   launch_number=detail['launch_number'], stage=detail['stage'])
        notice_id = db.notify(wave_id,notice_candidate,text,self.recipients,self.max_age)
        if notice_id is not None:
            db.save_details(wave_id,detail)
            if not terminal and candidate.movement and not new_wave:
                previous = chosen[1]
                # A reported progression keeps historical route steps but
                # only the latest named destination/position remains active.
                current = set(detail['target_keys']) | set(detail['position_keys'])
                db.close_targets(wave_id,[row['location'] for row in previous if row['location'] not in current])
        if terminal:
            # Close only matching targets; unrelated targets stay active.
            close = [x['location'] for x in targets if any(compatible(location,x['location']) for location in candidate.locations)]
            current = detail['target_keys'] + detail['position_keys']
            if any(compatible(key, location) for location in current) and detail['position_keys']:
                close.extend(detail['position_keys'])
                close.extend(detail['target_keys'])
            db.close_targets(wave_id,close+list(candidate.locations))
        if notice_id is None:
            return None, 'duplicate_fact'
        return (notice_id,text), 'queued'

    async def handle(self, message, now=None):
        now = _utc(now or utc_now())
        message = replace(message,published_at=_utc(message.published_at))
        accepted, reasons = [], []
        stale = False
        # No awaits inside this transaction. A process crash cannot save an
        # input without also saving its decisions and pending deliveries.
        with self.database.connection:
            future = message.published_at > now+timedelta(seconds=30)
            # Do not mark a future report as consumed: replay after time recovery.
            if future:
                fresh, text_hash = False, hashlib.sha256(message.text.encode()).hexdigest()
            else:
                fresh, text_hash = self.database.save_source(message,now)
            if future:
                reasons.append('future_timestamp')
            elif not fresh:
                reasons.append('duplicate_source')
            elif now-message.published_at > self.max_age:
                stale = True
                reasons.append('stale')
            else:
                candidates, decisions = analyze(message.text,message.published_at)
                for fragment, reason in decisions:
                    if reason != 'candidate':
                        self.database.decision(message,text_hash,fragment,reason,now)
                for candidate in candidates:
                    if candidate.contextual and any(c.has_kab_term and c.locations for c in candidates):
                        # analyze() has already rejected mixed/unsafe post
                        # context. An explicit KAB clause supplies the subject.
                        candidate = replace(candidate, contextual=False)
                    if message.edited and candidate.fact_type not in TERMINAL_TYPES and len(candidate.locations) > 1:
                        linked = message_waves(self.database, self.database.recent_waves(candidate.published_at, self.max_age, active=False), message.channel, message.message_id)
                        if len(linked) == 1:
                            known = {row['location'] for row in linked[0][1]}
                            additions = [(key, label) for key, label in zip(candidate.locations, candidate.location_labels)
                                         if key not in known and not (key.startswith('hromada:') and any(scope(key) == scope(old) for old in known))]
                            if additions:
                                candidate = replace(candidate, locations=tuple(key for key, _ in additions), location_labels=tuple(label for _, label in additions))
                    parts = [candidate]
                    for part in parts:
                        notice,reason = self._accept_one(part,message,now)
                        reasons.append(reason)
                        wave_id = (self.database.connection.execute('SELECT wave_id FROM notifications WHERE id=?',(notice[0],)).fetchone()[0]
                                   if notice else None)
                        self.database.decision(message,text_hash,part.text,reason,now,wave_id)
                        if notice:
                            accepted.append(notice)
                # Several clauses about the same group in one publication are
                # one update. Keep all semantic facts for deduplication, but
                # deliver only its final state. This adds no waiting window.
                final = {}
                for notice in accepted:
                    wave_id = self.database.connection.execute('SELECT wave_id FROM notifications WHERE id=?', (notice[0],)).fetchone()[0]
                    if wave_id in final:
                        self.database.connection.execute("UPDATE deliveries SET status='superseded' WHERE notification_id=? AND status='pending' AND attempts=0", (final[wave_id][0],))
                    final[wave_id] = notice
                accepted = list(final.values())
            if stale or 'future_timestamp' in reasons:
                self.database.decision(message,text_hash,message.text,reasons[0],now)
        if accepted:
            for event in self.delivery_events.values():
                event.set()
        sent_ids = await self.dispatch(now) if self.auto_dispatch else set()
        return PipelineResult(sent=any(n in sent_ids for n,_ in accepted),
                              duplicate=bool(reasons) and all(x.startswith('duplicate') for x in reasons),
                              stale=stale,text='\n\n'.join(t for _,t in accepted) or None,queued=len(accepted))

    async def dispatch(self, now=None):
        chats = self.database.connection.execute("SELECT DISTINCT chat_id FROM deliveries WHERE status='pending'").fetchall()
        results = await asyncio.gather(*(self.dispatch_to(row['chat_id'],now) for row in chats))
        return set().union(*results) if results else set()

    async def dispatch_to(self, chat_id, now=None):
        from .sender import DeliveryExpired, TelegramError
        delivered = set()
        lock = self._dispatch_locks.setdefault(chat_id,asyncio.Lock())
        async with lock:
            # A slow recipient must not block any other recipient. Each chat
            # retains its own chronological queue and dispatch lock.
            for _ in range(100):
                at = _utc(now or utc_now())
                due = self.database.due_deliveries(at,chat_id)
                if not due:
                    break
                for row in due:
                    at = _utc(now or utc_now())
                    if at > datetime.fromisoformat(row['expires_at']):
                        self.database.due_deliveries(at)
                        continue
                    if row['chat_id'] not in self.recipients:
                        self.database.delivery_result(row['id'],at,'recipient_removed',True)
                        continue
                    try:
                        if hasattr(self.sender,'send_notification'):
                            await self.sender.send_notification(row['chat_id'],row['text'],datetime.fromisoformat(row['expires_at']))
                        elif hasattr(self.sender,'send_to'):
                            await self.sender.send_to(row['chat_id'],row['text'])
                        else:
                            await self.sender.send(row['text'])
                    except DeliveryExpired:
                        self.database.expire_delivery(row['id'])
                    except Exception as error:
                        permanent = isinstance(error,TelegramError) and error.permanent
                        retry = error.retry_after if isinstance(error,TelegramError) else 0
                        # Error types only: never persist tokens or request URLs.
                        self.database.delivery_result(row['id'],at,type(error).__name__,permanent,retry)
                        LOG.warning('Помилка доставки #%s: %s',row['id'],type(error).__name__)
                    else:
                        self.database.delivery_result(row['id'],_utc(now or utc_now()))
                        delivered.add(row['notification_id'])
                        LOG.info('Доставлено сповіщення #%s',row['notification_id'])
        return delivered
