"""Repositório da clínica: contatos, pacientes e consultas no schema `clinica`."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from psycopg_pool import AsyncConnectionPool

from app.db.names import first_name, name_key
from app.whatsapp.payload import phone_from_chat_id


@dataclass(frozen=True)
class BookingRecord:
    chat_id: str
    contact_name: str
    nome_paciente: str
    convenio: str
    email: str | None
    evento_id: str
    especialidade: str
    tipo_consulta: str
    inicio: datetime
    fim: datetime


@dataclass(frozen=True)
class PatientDetails:
    nome: str
    convenio: str | None
    email: str | None
    ultima_especialidade: str | None
    ultima_consulta: datetime | None


class ClinicRepository(Protocol):
    async def touch_contact(self, chat_id: str, nome_whatsapp: str) -> None: ...
    async def known_patients(self, chat_id: str) -> list[str]: ...
    async def patient_details(self, chat_id: str, nome: str) -> PatientDetails | None: ...
    async def record_booking(self, booking: BookingRecord) -> None: ...
    async def record_reschedule(self, evento_id: str, inicio: datetime, fim: datetime) -> bool: ...
    async def record_cancellation(self, evento_id: str) -> bool: ...


_UPSERT_CONTATO = """
    insert into clinica.contatos (chat_id, telefone, nome_whatsapp)
    values (%s, %s, nullif(%s, ''))
    on conflict (chat_id) do update set
        nome_whatsapp = coalesce(nullif(excluded.nome_whatsapp, ''), clinica.contatos.nome_whatsapp),
        ultima_mensagem_em = now()
    returning id
"""

_UPSERT_PACIENTE = """
    insert into clinica.pacientes (contato_id, nome, nome_chave, convenio, email)
    values (%s, %s, %s, %s, %s)
    on conflict (contato_id, nome_chave) do update set
        nome = excluded.nome,
        convenio = excluded.convenio,
        email = coalesce(excluded.email, clinica.pacientes.email),
        atualizado_em = now()
    returning id
"""

# Pacientes do contato, do mais recente (última consulta ou criação) para o mais antigo.
_PACIENTES_DO_CONTATO = """
    select p.id, p.nome, p.nome_chave, p.convenio, p.email
    from clinica.pacientes p
    join clinica.contatos c on c.id = p.contato_id
    left join clinica.consultas k on k.paciente_id = p.id
    where c.chat_id = %s
    group by p.id
    order by coalesce(max(k.inicio), p.criado_em) desc, p.criado_em desc
"""

_ULTIMA_CONSULTA = """
    select especialidade, inicio
    from clinica.consultas
    where paciente_id = %s and status <> 'cancelada'
    order by inicio desc
    limit 1
"""


class PostgresClinicRepository:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def touch_contact(self, chat_id: str, nome_whatsapp: str) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                _UPSERT_CONTATO, (chat_id, phone_from_chat_id(chat_id), nome_whatsapp or "")
            )

    async def _pacientes(self, chat_id: str) -> list[dict]:
        async with self._pool.connection() as conn:
            cur = await conn.execute(_PACIENTES_DO_CONTATO, (chat_id,))
            return await cur.fetchall()

    async def known_patients(self, chat_id: str) -> list[str]:
        pacientes = await self._pacientes(chat_id)
        repetidos = Counter(name_key(first_name(p["nome"])) for p in pacientes)
        return [
            p["nome"] if repetidos[name_key(first_name(p["nome"]))] > 1 else first_name(p["nome"])
            for p in pacientes
        ]

    async def patient_details(self, chat_id: str, nome: str) -> PatientDetails | None:
        pacientes = await self._pacientes(chat_id)
        chave = name_key(nome)
        achado = next((p for p in pacientes if p["nome_chave"] == chave), None)
        if achado is None:
            candidatos = [p for p in pacientes if name_key(first_name(p["nome"])) == chave]
            if len(candidatos) != 1:
                return None
            achado = candidatos[0]
        async with self._pool.connection() as conn:
            cur = await conn.execute(_ULTIMA_CONSULTA, (achado["id"],))
            ultima = await cur.fetchone()
        return PatientDetails(
            nome=achado["nome"],
            convenio=achado["convenio"],
            email=achado["email"],
            ultima_especialidade=ultima["especialidade"] if ultima else None,
            ultima_consulta=ultima["inicio"] if ultima else None,
        )

    async def record_booking(self, booking: BookingRecord) -> None:
        async with self._pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                _UPSERT_CONTATO,
                (
                    booking.chat_id,
                    phone_from_chat_id(booking.chat_id),
                    booking.contact_name or "",
                ),
            )
            contato_id = (await cur.fetchone())["id"]
            cur = await conn.execute(
                _UPSERT_PACIENTE,
                (
                    contato_id,
                    booking.nome_paciente,
                    name_key(booking.nome_paciente),
                    booking.convenio,
                    booking.email,
                ),
            )
            paciente_id = (await cur.fetchone())["id"]
            cur = await conn.execute(
                """
                insert into clinica.consultas
                    (evento_id, contato_id, paciente_id, especialidade, convenio,
                     tipo, inicio, fim, status)
                values (%s, %s, %s, %s, %s, %s, %s, %s, 'agendada')
                returning id
                """,
                (
                    booking.evento_id,
                    contato_id,
                    paciente_id,
                    booking.especialidade,
                    booking.convenio,
                    booking.tipo_consulta,
                    booking.inicio,
                    booking.fim,
                ),
            )
            consulta_id = (await cur.fetchone())["id"]
            await conn.execute(
                """
                insert into clinica.consulta_eventos (consulta_id, tipo, inicio_novo)
                values (%s, 'agendada', %s)
                """,
                (consulta_id, booking.inicio),
            )

    async def record_reschedule(self, evento_id: str, inicio: datetime, fim: datetime) -> bool:
        async with self._pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "select id, inicio from clinica.consultas"
                " where evento_id = %s and status = 'agendada' for update",
                (evento_id,),
            )
            atual = await cur.fetchone()
            if atual is None:
                return False
            await conn.execute(
                """
                update clinica.consultas
                set inicio = %s, fim = %s, reagendamentos = reagendamentos + 1,
                    atualizado_em = now()
                where id = %s
                """,
                (inicio, fim, atual["id"]),
            )
            await conn.execute(
                """
                insert into clinica.consulta_eventos (consulta_id, tipo, inicio_anterior, inicio_novo)
                values (%s, 'reagendada', %s, %s)
                """,
                (atual["id"], atual["inicio"], inicio),
            )
            return True

    async def record_cancellation(self, evento_id: str) -> bool:
        async with self._pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                """
                update clinica.consultas
                set status = 'cancelada', cancelado_em = now(), atualizado_em = now()
                where evento_id = %s and status = 'agendada'
                returning id
                """,
                (evento_id,),
            )
            linha = await cur.fetchone()
            if linha is None:
                return False
            await conn.execute(
                "insert into clinica.consulta_eventos (consulta_id, tipo) values (%s, 'cancelada')",
                (linha["id"],),
            )
            return True
