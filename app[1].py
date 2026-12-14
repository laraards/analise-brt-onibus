import streamlit as st
import pandas as pd
import plotly.express as px
from datetime import date
from google.cloud import bigquery
from google.oauth2 import service_account

PROJECT_ID = "mobilidade-rio"

LINHAS_ONIBUS = [
    "371", "606", "SP864", "629", "232", "249", "639", "565",
    "908", "878", "838", "864", "803", "457", "917"
]
LINHAS_BRT = [
    "10", "11", "12", "13", "14", "17", "22", "25", "31",
    "35", "38", "40", "41", "42", "50", "51", "52", "60", "61"
]

st.set_page_config(
    page_title="Mobilidade Rio — Ônibus e BRT",
    page_icon="🚌",
    layout="wide"
)

@st.cache_resource
def conectar_bigquery():
    """Cria o cliente usando os Secrets configurados no Streamlit."""
    info = dict(st.secrets["gcp_service_account"])
    credenciais = service_account.Credentials.from_service_account_info(info)
    return bigquery.Client(project=PROJECT_ID, credentials=credenciais)

def executar_consulta(sql, parametros):
    cliente = conectar_bigquery()
    config = bigquery.QueryJobConfig(query_parameters=parametros)
    return cliente.query(sql, job_config=config).to_dataframe()

@st.cache_data(ttl=1800, show_spinner=False)
def buscar_onibus(data_inicio, data_fim):
    sql = """
    WITH viagens AS (
        SELECT
            TRIM(UPPER(servico_realizado)) AS linha,
            vista AS itinerario,
            CASE
                WHEN EXTRACT(DAYOFWEEK FROM data) IN (1, 7)
                THEN 'Fim de Semana' ELSE 'Dia Útil'
            END AS tipo_dia,
            EXTRACT(HOUR FROM datetime_partida) AS hora,
            TIMESTAMP_DIFF(
                datetime_partida,
                LAG(datetime_partida) OVER (
                    PARTITION BY TRIM(UPPER(servico_realizado)), sentido, data
                    ORDER BY datetime_partida
                ),
                SECOND
            ) / 60.0 AS headway_min
        FROM `rj-smtr.projeto_subsidio_sppo.viagem_completa`
        WHERE data BETWEEN @data_inicio AND @data_fim
          AND TRIM(UPPER(servico_realizado)) IN UNNEST(@linhas)
    ),
    viagens_resumo AS (
        SELECT
            linha,
            ANY_VALUE(itinerario) AS itinerario,
            tipo_dia,
            hora,
            COUNT(*) AS viagens_realizadas,
            ROUND(AVG(headway_min), 1) AS intervalo_medio_min
        FROM viagens
        WHERE headway_min BETWEEN 1 AND 180
        GROUP BY linha, tipo_dia, hora
    ),
    demanda AS (
        SELECT
            TRIM(UPPER(servico_jae)) AS linha,
            CASE
                WHEN EXTRACT(DAYOFWEEK FROM data) IN (1, 7)
                THEN 'Fim de Semana' ELSE 'Dia Útil'
            END AS tipo_dia,
            hora,
            COUNT(*) AS total_passageiros
        FROM `rj-smtr.bilhetagem.transacao`
        WHERE data BETWEEN @data_inicio AND @data_fim
          AND TRIM(UPPER(servico_jae)) IN UNNEST(@linhas)
          AND TRIM(UPPER(modo)) IN ('ÔNIBUS', 'ONIBUS')
        GROUP BY linha, tipo_dia, hora
    )
    SELECT
        v.linha, v.itinerario, v.tipo_dia, v.hora,
        v.viagens_realizadas, v.intervalo_medio_min,
        d.total_passageiros,
        ROUND(
            SAFE_DIVIDE(d.total_passageiros, v.viagens_realizadas), 1
        ) AS pax_por_veiculo,
        ROUND(
            SAFE_DIVIDE(
                SAFE_DIVIDE(d.total_passageiros, v.viagens_realizadas),
                75.0
            ) * 100, 1
        ) AS lotacao_pct
    FROM viagens_resumo v
    INNER JOIN demanda d USING (linha, tipo_dia, hora)
    ORDER BY v.linha, v.tipo_dia, v.hora
    """
    params = [
        bigquery.ScalarQueryParameter("data_inicio", "DATE", data_inicio),
        bigquery.ScalarQueryParameter("data_fim", "DATE", data_fim),
        bigquery.ArrayQueryParameter("linhas", "STRING", LINHAS_ONIBUS),
    ]
    return executar_consulta(sql, params)

@st.cache_data(ttl=1800, show_spinner=False)
def buscar_brt(data_inicio, data_fim):
    linhas_com_prefixo = (
        LINHAS_BRT
        + [f"B{x}" for x in LINHAS_BRT]
        + [f"BRT{x}" for x in LINHAS_BRT]
    )
    sql_viagens = """
    WITH viagens AS (
        SELECT
            TRIM(UPPER(servico_realizado)) AS linha,
            CASE
                WHEN EXTRACT(DAYOFWEEK FROM data) IN (1, 7)
                THEN 'Fim de Semana' ELSE 'Dia Útil'
            END AS tipo_dia,
            EXTRACT(HOUR FROM datetime_partida) AS hora,
            TIMESTAMP_DIFF(
                datetime_partida,
                LAG(datetime_partida) OVER (
                    PARTITION BY TRIM(UPPER(servico_realizado)), sentido, data
                    ORDER BY datetime_partida
                ),
                SECOND
            ) / 60.0 AS headway_min
        FROM `rj-smtr.projeto_subsidio_sppo.viagem_completa`
        WHERE data BETWEEN @data_inicio AND @data_fim
          AND (
              UPPER(consorcio) LIKE '%MOBI%'
              OR UPPER(consorcio) LIKE '%BRT%'
              OR TRIM(UPPER(servico_realizado)) IN UNNEST(@linhas)
          )
    )
    SELECT
        linha, tipo_dia, hora,
        COUNT(*) AS viagens_realizadas,
        ROUND(AVG(headway_min), 1) AS intervalo_medio_min
    FROM viagens
    WHERE headway_min BETWEEN 1 AND 180
    GROUP BY linha, tipo_dia, hora
    ORDER BY linha, tipo_dia, hora
    """
    sql_estacoes = """
    SELECT
        TRIM(UPPER(servico_jae)) AS estacao,
        CASE
            WHEN EXTRACT(DAYOFWEEK FROM data) IN (1, 7)
            THEN 'Fim de Semana' ELSE 'Dia Útil'
        END AS tipo_dia,
        hora,
        COUNT(*) AS total_passageiros
    FROM `rj-smtr.bilhetagem.transacao`
    WHERE data BETWEEN @data_inicio AND @data_fim
      AND UPPER(modo) = 'BRT'
    GROUP BY estacao, tipo_dia, hora
    ORDER BY estacao, tipo_dia, hora
    """
    common = [
        bigquery.ScalarQueryParameter("data_inicio", "DATE", data_inicio),
        bigquery.ScalarQueryParameter("data_fim", "DATE", data_fim),
    ]
    params_viagens = common + [
        bigquery.ArrayQueryParameter("linhas", "STRING", linhas_com_prefixo)
    ]
    df_viagens = executar_consulta(sql_viagens, params_viagens)
    df_estacoes = executar_consulta(sql_estacoes, common)
    return df_viagens, df_estacoes

def mostrar_vazio(mensagem):
    st.info(mensagem)

st.title("🚌 Monitoramento de Mobilidade Urbana — Rio de Janeiro")
st.markdown(
    "Análise de oferta de viagens, intervalos entre veículos e demanda "
    "registrada na bilhetagem Jaé para ônibus convencionais e BRT."
)

with st.sidebar:
    st.header("Parâmetros da consulta")
    data_inicio = st.date_input("Data inicial", value=date(2026, 7, 13))
    data_fim = st.date_input("Data final", value=date(2026, 7, 26))
    consultar = st.button("Buscar dados", type="primary", use_container_width=True)

if data_inicio > data_fim:
    st.error("A data inicial precisa ser anterior ou igual à data final.")
    st.stop()

if "dados_carregados" not in st.session_state:
    st.session_state.dados_carregados = False

if consultar or not st.session_state.dados_carregados:
    try:
        with st.spinner("Consultando dados da SMTR no BigQuery..."):
            st.session_state.df_onibus = buscar_onibus(data_inicio, data_fim)
            (
                st.session_state.df_brt_viagens,
                st.session_state.df_brt_estacoes,
            ) = buscar_brt(data_inicio, data_fim)
            st.session_state.periodo = (data_inicio, data_fim)
            st.session_state.dados_carregados = True
    except KeyError:
        st.error(
            "Credenciais não configuradas. Adicione a seção "
            "[gcp_service_account] em Settings → Secrets no Streamlit."
        )
        st.stop()
    except Exception as erro:
        st.error(f"Não foi possível consultar o BigQuery: {erro}")
        st.info(
            "Confira as permissões da conta de serviço, o faturamento do "
            "projeto mobilidade-rio e o acesso às tabelas públicas rj-smtr."
        )
        st.stop()

df_onibus = st.session_state.df_onibus
df_brt_viagens = st.session_state.df_brt_viagens
df_brt_estacoes = st.session_state.df_brt_estacoes

if df_onibus.empty and df_brt_viagens.empty and df_brt_estacoes.empty:
    st.warning("A consulta não retornou registros para o período selecionado.")

aba1, aba2 = st.tabs([
    "🔍 Consulta Interativa por Linha / Estação",
    "📊 Respostas às Perguntas da Análise"
])

with aba1:
    col1, col2 = st.columns([1, 2])
    modal = col1.selectbox(
        "Selecione o modal:",
        [
            "Ônibus (SPPO)",
            "BRT — Intervalo das Linhas",
            "BRT — Estações e Terminais (Jaé)",
        ],
    )

    if modal == "Ônibus (SPPO)":
        if df_onibus.empty:
            mostrar_vazio("Não há dados de ônibus para o período selecionado.")
        else:
            linhas = sorted(df_onibus["linha"].dropna().unique().tolist())
            linha = col2.selectbox("Escolha a linha de ônibus:", linhas)
            dados_linha = df_onibus[df_onibus["linha"] == linha].sort_values("hora")
            geral = (
                dados_linha.groupby(["hora", "itinerario"], as_index=False)
                .agg(
                    total_passageiros=("total_passageiros", "sum"),
                    lotacao_pct=("lotacao_pct", "mean"),
                    intervalo_medio_min=("intervalo_medio_min", "mean"),
                )
                .round(1)
            )
            if not geral.empty:
                pico = geral.loc[geral["lotacao_pct"].idxmax()]
                m1, m2, m3, m4 = st.columns(4)
                m1.metric("Itinerário", str(pico["itinerario"]))
                m2.metric("Horário mais cheio", f"{int(pico['hora']):02d}:00h")
                m3.metric("Lotação no pico", f"{pico['lotacao_pct']}%")
                m4.metric(
                    "Intervalo médio",
                    f"{round(geral['intervalo_medio_min'].mean(), 1)} min",
                )
                g1, g2 = st.columns(2)
                fig_pax = px.bar(
                    geral, x="hora", y="total_passageiros", color="lotacao_pct",
                    color_continuous_scale="YlOrRd",
                    title=f"Passageiros por hora — Linha {linha}",
                    labels={
                        "hora": "Hora do dia",
                        "total_passageiros": "Passageiros",
                        "lotacao_pct": "Lotação (%)",
                    },
                )
                fig_pax.update_xaxes(dtick=1)
                g1.plotly_chart(fig_pax, use_container_width=True)
                fig_int = px.line(
                    geral, x="hora", y="intervalo_medio_min", markers=True,
                    title=f"Intervalo médio entre ônibus — Linha {linha}",
                    labels={
                        "hora": "Hora do dia",
                        "intervalo_medio_min": "Intervalo médio (min)",
                    },
                )
                fig_int.update_xaxes(dtick=1)
                g2.plotly_chart(fig_int, use_container_width=True)

                st.subheader("Dia útil vs. fim de semana")
                f1, f2 = st.columns(2)
                fig_f1 = px.line(
                    dados_linha, x="hora", y="lotacao_pct",
                    color="tipo_dia", markers=True,
                    title="Lotação por hora",
                    labels={"hora": "Hora do dia", "lotacao_pct": "Lotação (%)"},
                )
                fig_f1.add_hline(y=100, line_dash="dash", line_color="red")
                fig_f1.update_xaxes(dtick=1)
                f1.plotly_chart(fig_f1, use_container_width=True)
                fig_f2 = px.line(
                    dados_linha, x="hora", y="intervalo_medio_min",
                    color="tipo_dia", markers=True,
                    title="Intervalo médio por hora",
                    labels={
                        "hora": "Hora do dia",
                        "intervalo_medio_min": "Intervalo médio (min)",
                    },
                )
                fig_f2.update_xaxes(dtick=1)
                f2.plotly_chart(fig_f2, use_container_width=True)

    elif modal == "BRT — Intervalo das Linhas":
        if df_brt_viagens.empty:
            mostrar_vazio("Não há dados de viagens BRT para o período selecionado.")
        else:
            linhas = sorted(df_brt_viagens["linha"].dropna().unique().tolist())
            linha = col2.selectbox("Escolha o serviço BRT:", linhas)
            dados_linha = df_brt_viagens[
                df_brt_viagens["linha"] == linha
            ].sort_values("hora")
            if not dados_linha.empty:
                pico = dados_linha.loc[dados_linha["viagens_realizadas"].idxmax()]
                m1, m2, m3 = st.columns(3)
                m1.metric("Serviço BRT", f"Linha {linha}")
                m2.metric(
                    "Maior oferta",
                    f"{int(pico['hora']):02d}:00h",
                    f"{int(pico['viagens_realizadas'])} viagens",
                )
                m3.metric(
                    "Intervalo médio",
                    f"{dados_linha['intervalo_medio_min'].mean():.1f} min",
                )
                g1, g2 = st.columns(2)
                fig_v = px.bar(
                    dados_linha, x="hora", y="viagens_realizadas",
                    color="tipo_dia", barmode="group",
                    title=f"Viagens realizadas por hora — BRT {linha}",
                    labels={
                        "hora": "Hora do dia",
                        "viagens_realizadas": "Viagens",
                        "tipo_dia": "Período",
                    },
                )
                fig_v.update_xaxes(dtick=1)
                g1.plotly_chart(fig_v, use_container_width=True)
                fig_i = px.line(
                    dados_linha, x="hora", y="intervalo_medio_min",
                    color="tipo_dia", markers=True,
                    title=f"Intervalo médio — BRT {linha}",
                    labels={
                        "hora": "Hora do dia",
                        "intervalo_medio_min": "Intervalo médio (min)",
                        "tipo_dia": "Período",
                    },
                )
                fig_i.update_xaxes(dtick=1)
                g2.plotly_chart(fig_i, use_container_width=True)

    else:
        if df_brt_estacoes.empty:
            mostrar_vazio("Não há dados de estações BRT para o período selecionado.")
        else:
            estacoes = sorted(df_brt_estacoes["estacao"].dropna().unique().tolist())
            estacao = col2.selectbox("Escolha a estação ou terminal BRT:", estacoes)
            dados_est = df_brt_estacoes[
                df_brt_estacoes["estacao"] == estacao
            ].sort_values("hora")
            if not dados_est.empty:
                pico = dados_est.loc[dados_est["total_passageiros"].idxmax()]
                m1, m2, m3 = st.columns(3)
                m1.metric("Estação / terminal", estacao)
                m2.metric("Horário de pico", f"{int(pico['hora']):02d}:00h")
                m3.metric(
                    "Total de embarques",
                    f"{int(dados_est['total_passageiros'].sum()):,}".replace(",", "."),
                )
                fig = px.bar(
                    dados_est, x="hora", y="total_passageiros",
                    color="tipo_dia", barmode="group",
                    title=f"Acesso de passageiros por hora — {estacao}",
                    labels={
                        "hora": "Hora do dia",
                        "total_passageiros": "Embarques (Jaé)",
                        "tipo_dia": "Período",
                    },
                )
                fig.update_xaxes(dtick=1)
                st.plotly_chart(fig, use_container_width=True)

with aba2:
    st.subheader("1. Em quais horários as linhas de ônibus ficam mais cheias?")
    if df_onibus.empty:
        mostrar_vazio("Sem dados de ônibus para construir esta análise.")
    else:
        piv_onibus = df_onibus.pivot_table(
            index="linha", columns="hora", values="lotacao_pct", aggfunc="mean"
        ).fillna(0)
        fig_q1 = px.imshow(
            piv_onibus, color_continuous_scale="YlOrRd", aspect="auto",
            labels={"x": "Hora do dia", "y": "Linha de ônibus", "color": "Lotação (%)"},
        )
        fig_q1.update_xaxes(dtick=1)
        st.plotly_chart(fig_q1, use_container_width=True)

        st.divider()
        st.subheader("2. Qual é o intervalo médio entre os ônibus?")
        res_o = (
            df_onibus.groupby("linha")["intervalo_medio_min"]
            .mean().round(1).reset_index()
            .sort_values("intervalo_medio_min", ascending=False)
        )
        fig_q2 = px.bar(
            res_o, x="linha", y="intervalo_medio_min",
            labels={
                "linha": "Linha de ônibus",
                "intervalo_medio_min": "Intervalo médio (min)",
            },
        )
        fig_q2.update_xaxes(type="category", tickangle=-45)
        st.plotly_chart(fig_q2, use_container_width=True)

        st.divider()
        st.subheader("3. Dias úteis vs. finais de semana — Ônibus")
        c1, c2 = st.columns(2)
        fds_lot = df_onibus.groupby(
            ["linha", "tipo_dia"], as_index=False
        )["lotacao_pct"].max()
        fig_fds1 = px.bar(
            fds_lot, x="linha", y="lotacao_pct", color="tipo_dia",
            barmode="group", title="Lotação máxima por linha",
            labels={
                "linha": "Linha", "lotacao_pct": "Lotação máxima (%)",
                "tipo_dia": "Período",
            },
        )
        fig_fds1.add_hline(y=100, line_dash="dash", line_color="red")
        fig_fds1.update_xaxes(type="category", tickangle=-45)
        c1.plotly_chart(fig_fds1, use_container_width=True)

        fds_int = df_onibus.groupby(
            ["linha", "tipo_dia"], as_index=False
        )["intervalo_medio_min"].mean().round(1)
        fig_fds2 = px.bar(
            fds_int, x="linha", y="intervalo_medio_min", color="tipo_dia",
            barmode="group", title="Intervalo médio por linha",
            labels={
                "linha": "Linha", "intervalo_medio_min": "Intervalo médio (min)",
                "tipo_dia": "Período",
            },
        )
        fig_fds2.update_xaxes(type="category", tickangle=-45)
        c2.plotly_chart(fig_fds2, use_container_width=True)

    st.divider()
    st.subheader("4. Em quais horários as estações e terminais BRT têm maior acesso?")
    if df_brt_estacoes.empty:
        mostrar_vazio("Sem dados de estações BRT para construir esta análise.")
    else:
        top10 = (
            df_brt_estacoes.groupby("estacao")["total_passageiros"]
            .sum().nlargest(10).index
        )
        df_top_brt = df_brt_estacoes[
            df_brt_estacoes["estacao"].isin(top10)
        ]
        b1, b2 = st.columns(2)
        brt_fds = df_top_brt.groupby(
            ["estacao", "tipo_dia"], as_index=False
        )["total_passageiros"].sum()
        fig_brt_fds = px.bar(
            brt_fds, y="estacao", x="total_passageiros",
            color="tipo_dia", barmode="group", orientation="h",
            title="Top 10 estações BRT: dia útil vs. fim de semana",
            labels={
                "estacao": "Estação / terminal",
                "total_passageiros": "Embarques (Jaé)",
                "tipo_dia": "Período",
            },
        )
        b1.plotly_chart(fig_brt_fds, use_container_width=True)

        piv_brt = df_top_brt.pivot_table(
            index="estacao", columns="hora",
            values="total_passageiros", aggfunc="sum"
        ).fillna(0)
        fig_q3 = px.imshow(
            piv_brt, color_continuous_scale="YlOrRd", aspect="auto",
            title="Mapa de calor por hora — Top 10 estações BRT",
            labels={
                "x": "Hora do dia",
                "y": "Estação / terminal BRT",
                "color": "Passageiros (Jaé)",
            },
        )
        fig_q3.update_xaxes(dtick=1)
        b2.plotly_chart(fig_q3, use_container_width=True)

st.caption(
    "Fonte: consultas às tabelas públicas da SMTR no BigQuery. "
    "Os resultados dependem da disponibilidade e do conteúdo das tabelas consultadas."
)
