import asyncio
import os
import html
import logging
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, Optional

from aiogram import Bot, Dispatcher, F, types
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

# --- SOZLAMALAR ---
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ROUND_SECONDS = 60       # Har raund uchun vaqt (soniya)
ELIMINATION_SCORE = -10  # Necha ballda o'yindan chiqadi (tez o'yin uchun -5 qilsa bo'ladi)
MIN_PLAYERS = 2          # Minimal o'yinchilar soni (ideal: 5 kishi)
MAX_PLAYERS = 10

logging.basicConfig(level=logging.INFO)
dp = Dispatcher()


@dataclass
class Player:
    user_id: int
    name: str
    score: int = 0
    alive: bool = True


@dataclass
class Game:
    chat_id: int
    creator_id: int
    lobby_msg_id: Optional[int] = None
    phase: str = "lobby"  # lobby | picking | finished
    round_num: int = 0
    players: Dict[int, Player] = field(default_factory=dict)
    picks: Dict[int, int] = field(default_factory=dict)
    announced_rules: set = field(default_factory=set)
    round_done: Optional[asyncio.Event] = None
    task: Optional[asyncio.Task] = None

    def alive_players(self):
        return [p for p in self.players.values() if p.alive]


games: Dict[int, Game] = {}
user_to_chat: Dict[int, int] = {}


def round_half_up(value: float) -> int:
    return int(value + 0.5)


def lobby_text(game: Game) -> str:
    players_list = "\n".join(
        f"{i}. {html.escape(p.name)}"
        for i, p in enumerate(game.players.values(), start=1)
    ) or "<i>Hozircha hech kim yo'q</i>"
    return (
        "♦️ <b>King of Diamonds — Raqam tanlash o'yini</b>\n\n"
        f"Qoida: 0–100 oralig'ida son tanlang. O'rtacha × 0.8 ga eng yaqin son yutadi.\n"
        f"Chiqib ketish chegarasi: <b>{ELIMINATION_SCORE} ball</b>\n\n"
        f"<b>O'yinchilar ({len(game.players)}/{MAX_PLAYERS}):</b>\n{players_list}"
    )


def lobby_keyboard(bot_username: str, chat_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="➕ O'yinga qo'shilish",
                url=f"https://t.me/{bot_username}?start=join_{chat_id}",
            )
        ],
        [
            InlineKeyboardButton(
                text="▶️ O'yinni boshlash",
                callback_data=f"start_{chat_id}",
            )
        ],
    ])


def cleanup_game(chat_id: int):
    game = games.pop(chat_id, None)
    if not game:
        return
    for uid in list(game.players.keys()):
        if user_to_chat.get(uid) == chat_id:
            user_to_chat.pop(uid, None)


# --- GURUH BUYRUQLARI ---
@dp.message(Command("newgame"))
async def cmd_newgame(message: types.Message, bot: Bot):
    if message.chat.type == "private":
        await message.answer("Bu buyruqni guruh ichida yuboring.")
        return

    chat_id = message.chat.id
    if chat_id in games:
        await message.answer("Bu guruhda allaqachon faol o'yin bor. Bekor qilish: /stopgame")
        return

    game = Game(chat_id=chat_id, creator_id=message.from_user.id)
    games[chat_id] = game
    bot_username = (await bot.me()).username

    sent = await message.answer(
        lobby_text(game),
        reply_markup=lobby_keyboard(bot_username, chat_id),
        parse_mode=ParseMode.HTML,
    )
    game.lobby_msg_id = sent.message_id


@dp.message(Command("stopgame"))
async def cmd_stopgame(message: types.Message):
    chat_id = message.chat.id
    game = games.get(chat_id)
    if not game:
        await message.answer("Faol o'yin topilmadi.")
        return
    if game.task and not game.task.done():
        game.task.cancel()
    cleanup_game(chat_id)
    await message.answer("🛑 O'yin to'xtatildi.")


# --- BOT LICHKASIDA QO'SHILISH VA RAQAM QABUL QILISH ---
@dp.message(Command("start"))
async def cmd_start(message: types.Message, command: CommandObject, bot: Bot):
    if message.chat.type != "private":
        return

    args = command.args or ""
    if args.startswith("join_"):
        try:
            chat_id = int(args.replace("join_", ""))
        except ValueError:
            await message.answer("Havola noto'g'ri.")
            return

        game = games.get(chat_id)
        if not game or game.phase != "lobby":
            await message.answer("O'yin topilmadi yoki allaqachon boshlangan.")
            return

        uid = message.from_user.id
        if uid in game.players:
            await message.answer("Siz allaqachon ushbu o'yindasiz.")
            return
        if len(game.players) >= MAX_PLAYERS:
            await message.answer("O'yinchilar limiti to'lgan.")
            return

        game.players[uid] = Player(user_id=uid, name=message.from_user.full_name)
        user_to_chat[uid] = chat_id
        await message.answer("✅ O'yinga qo'shildingiz! O'yin boshlanganda shu yerga 0–100 son yuborasiz.")

        bot_username = (await bot.me()).username
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=game.lobby_msg_id,
                text=lobby_text(game),
                reply_markup=lobby_keyboard(bot_username, chat_id),
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
    else:
        await message.answer(
            "♦️ <b>King of Diamonds boti</b>\n"
            "Meni guruhga qo'shing va <code>/newgame</code> buyrug'ini bering.",
            parse_mode=ParseMode.HTML,
        )


@dp.callback_query(F.data.startswith("start_"))
async def cb_start_game(callback: types.CallbackQuery, bot: Bot):
    chat_id = int(callback.data.replace("start_", ""))
    game = games.get(chat_id)

    if not game or game.phase != "lobby":
        await callback.answer("O'yin allaqachon boshlangan yoki tugagan.", show_alert=True)
        return

    if len(game.players) < MIN_PLAYERS:
        await callback.answer(f"Kamida {MIN_PLAYERS} kishi qo'shilishi kerak.", show_alert=True)
        return

    game.phase = "picking"
    await callback.answer("O'yin boshlandi!")
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass

    game.task = asyncio.create_task(run_game_loop(bot, chat_id))


@dp.message(F.chat.type == "private", F.text)
async def handle_private_pick(message: types.Message, bot: Bot):
    uid = message.from_user.id
    chat_id = user_to_chat.get(uid)
    if not chat_id or chat_id not in games:
        return

    game = games[chat_id]
    if game.phase != "picking":
        return

    player = game.players.get(uid)
    if not player or not player.alive:
        return

    if uid in game.picks:
        await message.answer("Bu raund uchun sonni allaqachon tanlagansiz.")
        return

    text = message.text.strip()
    if not text.isdigit():
        await message.answer("Faqat 0 dan 100 gacha butun son yuboring.")
        return

    num = int(text)
    if not (0 <= num <= 100):
        await message.answer("Son 0 dan 100 gacha bo'lishi kerak.")
        return

    game.picks[uid] = num
    await message.answer(f"🔒 Tanlovingiz qabul qilindi: <b>{num}</b>", parse_mode=ParseMode.HTML)

    alive_count = len(game.alive_players())
    if len(game.picks) == alive_count and game.round_done:
        game.round_done.set()
    else:
        await bot.send_message(
            chat_id,
            f"📩 {html.escape(player.name)} raqam tanladi ({len(game.picks)}/{alive_count}).",
            parse_mode=ParseMode.HTML,
        )


# --- ASOSIY O'YIN SIKLI ---
async def run_game_loop(bot: Bot, chat_id: int):
    game = games.get(chat_id)
    if not game:
        return
    bot_username = (await bot.me()).username

    try:
        while True:
            alive = game.alive_players()
            if len(alive) <= 1:
                break

            game.round_num += 1
            game.picks.clear()
            game.round_done = asyncio.Event()

            # Yangi qoida ochilishini tekshirish
            new_rules_text = []
            if len(alive) <= 4 and 1 not in game.announced_rules:
                game.announced_rules.add(1)
                new_rules_text.append("⚠️ <b>Yangi qoida #1:</b> Bir xil son tanlaganlar javobi bekor qilinadi (-1 ball).")
            if len(alive) <= 3 and 2 not in game.announced_rules:
                game.announced_rules.add(2)
                new_rules_text.append("⚠️ <b>Yangi qoida #2:</b> Aniq sonni topgan yutsa, qolganlar -2 ball oladi.")
            if len(alive) == 2 and 3 not in game.announced_rules:
                game.announced_rules.add(3)
                new_rules_text.append("⚠️ <b>Yangi qoida #3 (Final):</b> 0 va 100 tushsa, 100 tanlagan yutadi.")

            if new_rules_text:
                await bot.send_message(chat_id, "\n".join(new_rules_text), parse_mode=ParseMode.HTML)

            pick_btn = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(
                    text="🎯 Bot lichkasida raqam tanlash",
                    url=f"https://t.me/{bot_username}",
                )
            ]])

            await bot.send_message(
                chat_id,
                f"♦️ <b>{game.round_num}-raund boshlandi!</b>\n"
                f"Tirik o'yinchilar: {len(alive)}\n"
                f"Bot lichkasiga <b>0–100</b> oralig'ida son yuboring ({ROUND_SECONDS} soniya).",
                reply_markup=pick_btn,
                parse_mode=ParseMode.HTML,
            )

            for p in alive:
                try:
                    await bot.send_message(
                        p.user_id,
                        f"♦️ <b>{game.round_num}-raund!</b>\n0 dan 100 gacha son yuboring ({ROUND_SECONDS} soniya):",
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass

            try:
                await asyncio.wait_for(game.round_done.wait(), timeout=ROUND_SECONDS)
            except asyncio.TimeoutError:
                pass

            # --- RAUND NATIJASINI HISOBLASH ---
            alive_ids = [p.user_id for p in alive]
            alive_count = len(alive)
            winners = set()
            penalty = 1
            header = ""
            disqualified = set()

            if not game.picks:
                header = "⏱ Hech kim raqam tanlamadi. Barchaga -1 ball."
            else:
                values = list(game.picks.values())
                avg = sum(values) / len(values)
                target = avg * 0.8
                rounded_target = round_half_up(target)

                # 0 vs 100 final qoidasi
                if alive_count == 2 and len(game.picks) == 2 and set(values) == {0, 100}:
                    for uid, val in game.picks.items():
                        if val == 100:
                            winners.add(uid)
                    header = (
                        f"📊 O'rtacha: <b>{avg:.2f}</b> | Maqsad (×0.8): <b>{target:.2f}</b>\n"
                        f"🔥 <b>0 vs 100 qoidasi ishladi!</b> 100 tanlagan g'olib bo'ldi."
                    )
                else:
                    # Bir xil son qoidasi (4 yoki undan kam o'yinchida)
                    if alive_count <= 4:
                        counts = Counter(values)
                        for uid, val in game.picks.items():
                            if counts[val] > 1:
                                disqualified.add(uid)

                    eligible = {
                        uid: val for uid, val in game.picks.items()
                        if uid not in disqualified
                    }

                    if eligible:
                        min_dist = min(abs(val - target) for val in eligible.values())
                        winners = {
                            uid for uid, val in eligible.items()
                            if abs(abs(val - target) - min_dist) < 1e-9
                        }

                        # Aniq topish qoidasi (3 yoki undan kam o'yinchida)
                        if alive_count <= 3 and any(game.picks[uid] == rounded_target for uid in winners):
                            penalty = 2

                    header = (
                        f"📊 O'rtacha: <b>{avg:.2f}</b> | Maqsad (×0.8): <b>{target:.2f}</b>"
                    )
                    if penalty == 2:
                        header += f"\n🎯 <b>ANIQ TOPILDI ({rounded_target})!</b> Mag'lublarga -2 ball."
                    if not eligible:
                        header += "\n❌ Barcha sonlar takrorlandi — hech kim yutmadi."

            # Ballarni ayirish va chiqib ketganlarni tekshirish
            eliminated_now = []
            for p in alive:
                if p.user_id not in winners:
                    p.score -= penalty
                if p.score <= ELIMINATION_SCORE:
                    p.alive = False
                    eliminated_now.append(p.name)

            # Natija jadvali
            lines = [f"<b>{game.round_num}-raund natijasi:</b>", header, ""]
            for p in alive:
                pick_str = str(game.picks[p.user_id]) if p.user_id in game.picks else "tanlamadi"
                mark = "🏆" if p.user_id in winners else ("⛔" if p.user_id in disqualified else f"-{penalty}")
                status = " 💀" if not p.alive else ""
                lines.append(
                    f"• {html.escape(p.name)}: <b>{pick_str}</b> ({mark}) — jami: <b>{p.score}</b>{status}"
                )

            if eliminated_now:
                names = ", ".join(html.escape(n) for n in eliminated_now)
                lines.append(f"\n⚖️ <b>Tarozi to'ldi (chiqib ketdi):</b> {names}")

            await bot.send_message(chat_id, "\n".join(lines), parse_mode=ParseMode.HTML)
            await asyncio.sleep(5)

        # --- O'YIN YAKUNI ---
        survivors = game.alive_players()
        if len(survivors) == 1:
            winner = survivors[0]
            await bot.send_message(
                chat_id,
                f"👑 <b>O'YIN TUGADI! G'olib: {html.escape(winner.name)}</b> (Ball: {winner.score})",
                parse_mode=ParseMode.HTML,
            )
        else:
            await bot.send_message(chat_id, "💀 <b>O'YIN TUGADI!</b> Hech kim omon qolmadi.", parse_mode=ParseMode.HTML)
    except asyncio.CancelledError:
        pass
    finally:
        cleanup_game(chat_id)


async def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN environment variable topilmadi")
    bot = Bot(token=BOT_TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
