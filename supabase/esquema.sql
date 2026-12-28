-- esquema.sql
-- Base de datos del sismografo en Supabase (PostgreSQL). Se ejecuta una vez en el SQL Editor.
-- Sigue el modelo de datos del Entregable 1. El colector de la PC escribe con la clave
-- service_role (no la afecta RLS); la web lee con la sesion del usuario (RLS: solo autenticados).

-- ------------------------------------------------------------------ tablas
create table if not exists public.dispositivos (
    id               serial primary key,
    nombre           text not null unique,             -- p. ej. esp32-01 (ultimo nivel de la raiz MQTT)
    ubicacion        text,
    ultima_conexion  timestamptz,
    en_linea         boolean not null default false,
    alarma           jsonb,                            -- ultimo mensaje del topico alarma
    estado           jsonb                             -- ultimo mensaje del topico estado
);

create table if not exists public.lecturas (
    id              bigserial primary key,
    dispositivo_id  integer not null references public.dispositivos(id) on delete cascade,
    ts              timestamptz not null,
    seq             integer,
    rms             real not null,
    pico            real,
    ocupacion       real,
    onda            jsonb,                             -- 10 valores (20 Hz) de la ventana de 0,5 s
    diferido        boolean not null default false     -- llego despues, desde el almacenamiento temporal
);
create index if not exists lecturas_dispositivo_ts on public.lecturas (dispositivo_id, ts desc);

create table if not exists public.estado_dispositivo (
    id              bigserial primary key,
    dispositivo_id  integer not null references public.dispositivos(id) on delete cascade,
    ts              timestamptz not null default now(),
    uptime_s        integer,
    mem_libre       integer,
    mem_interna     integer,
    rssi_dbm        smallint,
    armado          boolean,
    modo_noche      boolean,
    pendientes      integer
);
create index if not exists estado_dispositivo_ts on public.estado_dispositivo (dispositivo_id, ts desc);

create table if not exists public.perfiles (
    id      uuid primary key references auth.users(id) on delete cascade,
    nombre  text,
    rol     text not null default 'operador',
    creado  timestamptz not null default now()
);

create table if not exists public.eventos (
    id               serial primary key,
    dispositivo_id   integer not null references public.dispositivos(id) on delete cascade,
    n_evento         integer,                          -- contador del ESP32 (vuelve a 1 al reiniciar)
    inicio           timestamptz not null,
    fin              timestamptz,
    duracion_s       real,
    rms_max          real,
    pico_max         real,
    nivel            text,                             -- leve, moderado o fuerte
    modo_noche       boolean,
    confirmado_por   uuid references public.perfiles(id),
    confirmado_ts    timestamptz,
    origen           text,                             -- el boton, la app o la web
    escalado         boolean not null default false,
    unique (dispositivo_id, inicio)                    -- un evento = dispositivo + hora de inicio
);
create index if not exists eventos_inicio on public.eventos (dispositivo_id, inicio desc);

create table if not exists public.comandos (
    id              serial primary key,
    ts              timestamptz not null default now(),
    usuario_id      uuid references public.perfiles(id),   -- vacio si llego desde IoT MQTT Panel
    dispositivo_id  integer references public.dispositivos(id) on delete cascade,
    origen          text not null,                          -- web o app
    accion          text not null,
    parametros      jsonb,
    resultado       text
);
create index if not exists comandos_ts on public.comandos (ts desc);

create table if not exists public.configuracion (
    id              serial primary key,
    dispositivo_id  integer references public.dispositivos(id) on delete cascade,
    ts              timestamptz not null default now(),
    usuario_id      uuid references public.perfiles(id),
    valores         jsonb not null
);

-- ------------------------------------------------------------------ perfil automatico de cada usuario
create or replace function public.crear_perfil() returns trigger
language plpgsql security definer set search_path = public as $$
begin
    insert into public.perfiles (id, nombre)
    values (new.id, coalesce(new.raw_user_meta_data->>'nombre', split_part(new.email, '@', 1)))
    on conflict (id) do nothing;
    return new;
end $$;

drop trigger if exists al_crear_usuario on auth.users;
create trigger al_crear_usuario after insert on auth.users
    for each row execute function public.crear_perfil();

-- perfiles de usuarios creados antes de este script
insert into public.perfiles (id, nombre)
select id, split_part(email, '@', 1) from auth.users
on conflict (id) do nothing;

-- ------------------------------------------------------------------ confirmar el ultimo evento
-- El ESP32 no siempre informa el numero de evento al confirmar (si el evento ya termino):
-- se marca el ultimo evento sin confirmar del dispositivo.
create or replace function public.confirmar_ultimo_evento(p_dispositivo integer, p_origen text,
                                                          p_escalado boolean, p_ts timestamptz)
returns void language sql as $$
    update public.eventos set confirmado_ts = p_ts, origen = p_origen, escalado = p_escalado
    where id = (select id from public.eventos
                where dispositivo_id = p_dispositivo and confirmado_ts is null
                order by inicio desc limit 1);
$$;

-- ------------------------------------------------------------------ seguridad (RLS)
alter table public.dispositivos       enable row level security;
alter table public.lecturas           enable row level security;
alter table public.estado_dispositivo enable row level security;
alter table public.perfiles           enable row level security;
alter table public.eventos            enable row level security;
alter table public.comandos           enable row level security;
alter table public.configuracion      enable row level security;

do $$
declare t text;
begin
    foreach t in array array['dispositivos', 'lecturas', 'estado_dispositivo', 'perfiles',
                             'eventos', 'comandos', 'configuracion'] loop
        execute format('drop policy if exists leer_autenticados on public.%I', t);
        execute format('create policy leer_autenticados on public.%I for select to authenticated using (true)', t);
    end loop;
end $$;

-- la web registra los comandos y los cambios de configuracion a nombre del usuario que los hizo
drop policy if exists registrar_propios on public.comandos;
create policy registrar_propios on public.comandos for insert to authenticated
    with check (usuario_id = auth.uid() and origen = 'web');
drop policy if exists actualizar_propios on public.comandos;
create policy actualizar_propios on public.comandos for update to authenticated
    using (usuario_id = auth.uid()) with check (usuario_id = auth.uid());
drop policy if exists registrar_propia on public.configuracion;
create policy registrar_propia on public.configuracion for insert to authenticated
    with check (usuario_id = auth.uid());

-- ------------------------------------------------------------------ tiempo real para el dashboard
do $$
declare t text;
begin
    foreach t in array array['lecturas', 'eventos', 'dispositivos', 'comandos'] loop
        begin
            execute format('alter publication supabase_realtime add table public.%I', t);
        exception when duplicate_object then null;
        end;
    end loop;
end $$;

-- ------------------------------------------------------------------ retencion: 10 dias de lecturas
-- El plan gratuito tiene 500 MB; las lecturas ocupan unos 40 MB por dia. Los eventos se guardan siempre.
do $$
begin
    create extension if not exists pg_cron;
    perform cron.unschedule('borrar-lecturas-viejas')
        where exists (select 1 from cron.job where jobname = 'borrar-lecturas-viejas');
    perform cron.schedule('borrar-lecturas-viejas', '15 3 * * *',
        $job$delete from public.lecturas where ts < now() - interval '10 days';
             delete from public.estado_dispositivo where ts < now() - interval '10 days'$job$);
exception when others then
    raise notice 'pg_cron no disponible (%): activarlo en Database > Extensions y repetir este bloque', sqlerrm;
end $$;
