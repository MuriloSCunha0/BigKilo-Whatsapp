"""
Máquina de estados do bot do Big Kilo (mensagens pré-definidas, sem IA).

Fluxo: saudação -> CEP -> menu -> montagem -> confirmação -> resumo carrinho
-> adicionar (bebida/sobremesa/refeição) -> endereço completo -> Pix.
"""

from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.utils import timezone

from asgiref.sync import sync_to_async

from bot.flows import montar_tela_acompanhamentos, parse_resposta_acompanhamentos
from bot.lembretes import ID_LEMBRETE_DESISTIR, ID_LEMBRETE_FINALIZAR
from bot.mensagens import (ID_MAIS, ID_VOLTAR, LINHA_VOLTAR, T, botoes, imagem, lista, lista_paginada,
                           normalizar_mensagens, texto_plano)

ID_RECOMECAR = "recomecar_pedido"
ID_ATENDENTE = "pedir_atendente"
ID_OUTRO_CEP = "outro_cep"
ID_NATAL = "natal"
ID_VER_MENU = "ver_menu"
# Botões que valem em qualquer tela. Tocados durante o atendimento humano, devolvem
# a conversa ao bot (texto livre continua indo só para o atendente).
_BOTOES_QUE_RETOMAM = {"lembrete_finalizar", "lembrete_desistir", ID_RECOMECAR, "voltar_menu",
                       ID_VER_MENU}

from cardapio.models import Categoria, Produto
from pedidos.models import (
    AreaEntrega, Cliente, ConfiguracaoLoja, ItemAcompanhamento, ItemPedido, Pedido, PerfilFluxo,
    SessaoBot, mensagem, preco_para, promocoes_exclusivas_ativas,
)


def _cliente(sessao):
    return Cliente.objects.filter(telefone=sessao.telefone).first()


def _ha_promo_global() -> bool:
    return Produto.objects.filter(ativo=True, desconto_percentual__gt=0).exists()


CENTAVO = Decimal("0.01")

# Teto de acompanhamentos oferecidos numa montagem. A lista da Cloud API só aceita 10
# linhas por vez, mas isso é resolvido paginando (ver multi_para_lista) — este número
# só evita um cardápio gigante virar uma sequência interminável de páginas.
MAX_ACOMP_LISTADOS = 30

def _get_tabela_pesos(modo: str, encomenda: bool) -> dict:
    if encomenda:
        return {"1": 1000}
    if modo == ItemPedido.Modo.COMPLETA:
        return {"1": 300, "2": 500, "3": 700}
    if modo == ItemPedido.Modo.GUARNICAO:
        return {"1": 500, "2": 700}
    # Modo.PROTEINA (grandes porções)
    return {"1": 500, "2": 700, "3": 1000}

SAUDACOES = {
    "oi", "oii", "olá", "ola", "opa", "eai", "e ai", "menu", "início", "inicio",
    "voltar", "bom dia", "boa tarde", "boa noite",
}

MENU_CATEGORIAS = {
    "4": (Categoria.Tipo.SANDUICHE, "Sanduíches"),
    "5": (Categoria.Tipo.SOPA, "Sopas"),
}

ESTADOS_TEXTO_LIVRE = {
    SessaoBot.Estado.PEDINDO_CEP,
    SessaoBot.Estado.PEDINDO_ENDERECO_COMPLETO,
    # O nome da loja é o único campo digitado do lojista: um shopping tem centenas
    # de lojas, então lista não serve. Todo o resto do caminho dele é toque.
    SessaoBot.Estado.PEDINDO_LOJA,
}

_MSG_INTERATIVO = T("Toque em uma das opções acima para continuar.")
# "Opção inválida" era a resposta para quem escrevia uma pergunta, inclusive na
# primeira tela. Soava como bronca; o que a pessoa precisa é saber o que fazer.
_ERR_LISTA = "Não entendi 🙂 Toque numa das opções abaixo."
_ERR_BOTOES = "Não entendi 🙂 Toque num dos botões abaixo."

_PRONTO = {"pronto", "ok", "continuar", "fim", "terminar"}
_SIM = {"1", "sim", "s", "ok", "confirmar", "certo"}
_NAO = {"2", "nao", "não", "n", "fechar", "finalizar"}
_CORRIGIR = {"2", "corrigir", "errado"}
_PULAR_BEBIDA = {"0", "nao", "não", "pular", "continuar", "n"}


def _moeda(v) -> str:
    return f"R$ {Decimal(str(v)):.2f}".replace(".", ",")


def _carrinho_vazio() -> dict:
    return {"endereco": {}, "itens": [], "montagem": {}, "fixo": {}, "_menu": {}, "encomenda": {}}


def _parse_data_futura(texto: str):
    """Interpreta dia/mês (ou dia/mês/ano) e devolve uma data futura, ou None."""
    from datetime import date, timedelta
    from django.utils import timezone
    import re

    hoje = timezone.localdate()
    texto = (texto or "").strip().lower()

    if "amanh" in texto or texto == "amanha":
        return hoje + timedelta(days=1)
    if "depois" in texto:
        return hoje + timedelta(days=2)

    match = re.search(r"(\d{1,2})\s*(?:/|-|\.|de)?\s*([a-z]+|\d{1,2})(?:\s*(?:/|-|\.|de)?\s*(\d{2,4}))?", texto)
    if not match:
        return None

    dia_str, mes_str, ano_str = match.groups()
    try:
        dia = int(dia_str)
        if mes_str.isdigit():
            mes = int(mes_str)
        else:
            meses = {"jan": 1, "fev": 2, "mar": 3, "abr": 4, "mai": 5, "jun": 6, 
                     "jul": 7, "ago": 8, "set": 9, "out": 10, "nov": 11, "dez": 12}
            mes = meses.get(mes_str[:3], 0)
            if not mes: return None

        ano = hoje.year
        if ano_str:
            ano = int(ano_str)
            if ano < 100:
                ano += 2000

        alvo = date(ano, mes, dia)
        if not ano_str and alvo <= hoje:
            alvo = date(hoje.year + 1, mes, dia)
        return alvo if alvo > hoje else None
    except ValueError:
        return None


def _cep_validado(carrinho: dict) -> bool:
    if (carrinho or {}).get("tipo_entrega") == "RETIRADA":
        return True
    end = (carrinho or {}).get("endereco") or {}
    return bool(end.get("cep") and end.get("area_id"))


def _endereco_completo(carrinho: dict) -> bool:
    end = (carrinho or {}).get("endereco") or {}
    return bool(end.get("rua") and end.get("cep"))


def _normalizar_cep(cep: str) -> str:
    digitos = "".join(c for c in (cep or "") if c.isdigit())
    if len(digitos) == 8:
        return f"{digitos[:5]}-{digitos[5:]}"
    return digitos


def _pagina(sessao, tela: str) -> int:
    """Pagina atual de uma tela de lista. Trocar de tela zera a contagem."""
    pag = sessao.carrinho_json.get("_pag") or {}
    return int(pag.get(tela) or 0) if pag.get("tela") == tela else 0


def _virar_pagina(sessao, tela: str):
    pag = sessao.carrinho_json.get("_pag") or {}
    atual = int(pag.get(tela) or 0) if pag.get("tela") == tela else 0
    sessao.carrinho_json["_pag"] = {"tela": tela, tela: atual + 1}


def _marcar_tela(sessao, tela: str):
    pag = sessao.carrinho_json.get("_pag") or {}
    if pag.get("tela") != tela:
        sessao.carrinho_json["_pag"] = {"tela": tela, tela: 0}


def _set_menu(sessao, mapa: dict):
    sessao.carrinho_json["_menu"] = {str(k): v for k, v in mapa.items()}


def _normalizar(txt: str) -> str:
    """Minúsculo, sem acento, sem pontuação: "LÍNGUA AO MOLHO MADEIRA" == "Lingua ao molho Madeira"."""
    import re
    import unicodedata
    t = unicodedata.normalize("NFKD", txt or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", t)).strip()


# Telas cujo menu aponta para produtos. Só nelas dá para casar um nome digitado: nas
# outras (tamanho, shopping) os ids são de outra tabela e o casamento acertaria errado.
_ESTADOS_COM_PRODUTO = {
    SessaoBot.Estado.ESCOLHENDO_ITENS, SessaoBot.Estado.ESCOLHENDO_FIXO,
    SessaoBot.Estado.LOJISTA_PROTEINA, SessaoBot.Estado.OFERTA_BEBIDA,
    SessaoBot.Estado.LOJISTA_SALADA, SessaoBot.Estado.MONTANDO_PRATO,
}


_SEM_ACOMP = {"sem", "nenhum", "nenhuma", "nada", "sem nada", "nao quero", "nao obrigado",
              "nao obrigada", "so a proteina", "so proteina", "so carne", "dispenso"}

_PALAVRAS_VAZIAS = {"quero", "queria", "gostaria", "pode", "ser", "com", "sem", "uma",
                    "por", "favor", "prato", "hoje", "esse", "essa", "este", "esta", "mais"}


def _resolver(sessao, texto: str):
    menu = sessao.carrinho_json.get("_menu", {})
    achado = menu.get((texto or "").strip())
    if achado is not None or sessao.estado_atual not in _ESTADOS_COM_PRODUTO:
        return achado
    # O cliente digitou o nome do prato em vez de tocar ("LÍNGUA AO MOLHO MADEIRA").
    # Aceita só quando aponta para UM item: "frango" com três pratos de frango segue
    # pedindo o toque, em vez de adivinhar e mandar o prato errado para a cozinha.
    alvo = _normalizar(texto)
    if len(alvo) < 4:
        return None
    ids = [v for v in menu.values() if isinstance(v, int)]
    if not ids:
        return None
    nomes = {p.id: _normalizar(p.nome) for p in Produto.objects.filter(id__in=ids)}
    ordem = [v for v in ids if v in nomes]  # mantém a ordem em que a tela mostrou
    exatos = [pid for pid in ordem if nomes[pid] == alvo]
    if exatos:
        return exatos[0]
    palavras = [w for w in alvo.split() if len(w) >= 3 and w not in _PALAVRAS_VAZIAS]
    if not palavras:
        return None
    # "quero carne" -> todas as palavras que sobram estão no nome de um prato só.
    parciais = [pid for pid in ordem
                if alvo in nomes[pid] or all(w in nomes[pid].split() for w in palavras)]
    # Dois cadastros com o mesmo nome contam como um prato só.
    return parciais[0] if len({nomes[p] for p in parciais}) == 1 else None


def _disponiveis(tipo: str, encomenda_data: str = None):
    qs = Produto.objects.filter(categoria__tipo=tipo, ativo=True).select_related("categoria")
    if encomenda_data:
        from datetime import date
        dt = date.fromisoformat(encomenda_data[:10])
        return [p for p in qs if p.disponivel_na_data(dt)]
    return [p for p in qs if p.disponivel_agora]


def _lista(produtos, com_preco=False, cliente=None):
    linhas, mapa = [], {}
    for i, p in enumerate(produtos, start=1):
        mapa[str(i)] = p.id
        preco = ""
        if com_preco:
            if p.modo_venda == Produto.ModoVenda.FAIXA:
                f = p.faixas.first()
                preco = f" (a partir de {_moeda(f.preco)})" if f else ""
            else:
                preco = f" ({_moeda(preco_para(p, cliente))})"
        linhas.append(f"{i} - {p.nome}{preco}")
    return "\n".join(linhas), mapa


def _rows_produtos(produtos, com_preco=False, cliente=None, max_rows=10):
    rows, mapa = [], {}
    for i, p in enumerate(produtos[:max_rows], start=1):
        kid = str(i)
        mapa[kid] = p.id
        nome = p.nome
        preco_desc = None
        if com_preco:
            if p.modo_venda == Produto.ModoVenda.FAIXA:
                f = p.faixas.first()
                preco_desc = f"a partir de {_moeda(f.preco)}" if f else None
            else:
                preco_desc = _moeda(preco_para(p, cliente))
        titulo = nome
        desc = preco_desc
        if len(nome) > 24:
            desc = f"{nome}" + (f" — {preco_desc}" if preco_desc else "")
            titulo = nome
        row = {"id": kid, "titulo": titulo}
        if desc:
            row["descricao"] = desc
        rows.append(row)
    return rows, mapa


def _linha_item_carrinho(it) -> str:
    prod = Produto.objects.filter(id=it.get("produto_id")).first()
    nome = prod.nome if prod else "Item"
    if it.get("modo") == ItemPedido.Modo.COMPLETA:
        extra = f" {it.get('peso_g')}g"
    elif it.get("peso_g"):
        extra = f" {it.get('peso_g')}g"
    elif it.get("variacao"):
        extra = f" ({it.get('variacao')})"
    else:
        extra = ""
    qtd = int(it.get("quantidade") or 1)
    sub = _moeda(it.get("subtotal", "0"))
    prefix = f"{qtd}x " if qtd > 1 else ""
    
    ac_str = ""
    ac_ids = it.get("acompanhamentos")
    if ac_ids:
        acs = Produto.objects.filter(id__in=ac_ids).values_list("nome", flat=True)
        if acs:
            ac_str = f"\n  └ Com: {', '.join(acs)}"
            
    return f"• {prefix}{nome}{extra} — {sub}{ac_str}"


def _avisos_promo(cliente, perfil=None) -> list[str]:
    avisos = []
    promos = promocoes_exclusivas_ativas(cliente)
    if promos:
        for pe in promos:
            avisos.append(
                pe.mensagem or f"🎁 Promoção exclusiva: {pe.produto.nome} com {pe.desconto_percentual:.0f}% off!"
            )
    elif _ha_promo_global():
        avisos.append(mensagem("ANUNCIO_PROMO", cliente, perfil=perfil))
    return avisos



def _tela_menu(sessao, perfil=None) -> list:
    sessao.estado_atual = SessaoBot.Estado.MENU_PRINCIPAL
    _set_menu(sessao, {})
    itens = sessao.carrinho_json["itens"]
    cab = ""
    if itens:
        total = sum(Decimal(str(i["subtotal"])) for i in itens)
        cab = f"🛒 Carrinho: {len(itens)} item(ns) - {_moeda(total)}\n\n"

    cfg = ConfiguracaoLoja.get()
    encomenda = bool(sessao.carrinho_json.get("encomenda"))
    cliente = _cliente(sessao)
    if encomenda:
        linhas = [
            {"id": "1", "titulo": mensagem("BTN_MENU_REFEICAO_ENC", cliente, perfil)},
            {"id": "2", "titulo": mensagem("BTN_MENU_GRANDES_ENC", cliente, perfil)},
        ]
    else:
        if itens:
            # Com carrinho cheio some só a Encomenda (opção 3): ela zera o carrinho e
            # passa para um atendente, o que jogaria fora o que o cliente já montou.
            # O resto continua disponível — ele pode adicionar o que quiser.
            linhas = [
                {"id": "1", "titulo": mensagem("BTN_MENU_REFEICAO", cliente, perfil)},
                {"id": "2", "titulo": mensagem("BTN_MENU_GRANDES", cliente, perfil)},
                {"id": "4", "titulo": mensagem("BTN_MENU_SANDUICHES", cliente, perfil)},
                {"id": "5", "titulo": mensagem("BTN_MENU_SOPAS", cliente, perfil)},
            ]
        else:
            # Ordem pedida pelo restaurante: a Ceia entre as grandes porções e os
            # sanduíches, enquanto estiver no prazo.
            natal = []
            if cfg.ceia_aberta:
                natal = [{"id": ID_NATAL, "titulo": mensagem("BTN_MENU_NATAL", cliente, perfil),
                          **({"descricao": f"Encomendas até {cfg.ceia_natal_ate:%d/%m}"}
                             if cfg.ceia_natal_ate else {})}]
            # Na temporada de Natal e Ano Novo a encomenda comum sai do menu: os
            # clientes confundiam com a da Ceia. Volta sozinha em 02/01.
            outro_dia = ([] if cfg.encomenda_comum_oculta else
                         [{"id": "3", "titulo": mensagem("BTN_MENU_ENCOMENDA", cliente, perfil)}])
            linhas = [
                {"id": "1", "titulo": mensagem("BTN_MENU_REFEICAO", cliente, perfil)},
                {"id": "2", "titulo": mensagem("BTN_MENU_GRANDES", cliente, perfil)},
                *natal,
                {"id": "4", "titulo": mensagem("BTN_MENU_SANDUICHES", cliente, perfil)},
                {"id": "5", "titulo": mensagem("BTN_MENU_SOPAS", cliente, perfil)},
                *outro_dia,
            ]
            if not cfg.esta_aberta:
                # Fechado não sai comida hoje, mas reservar a Ceia e encomendar, sim.
                linhas = natal + outro_dia
                if not linhas:
                    # Entre o fim da Ceia (22/12) e 01/01, fechado não sobra opção: uma
                    # lista vazia o WhatsApp recusa, e o cliente não receberia nada.
                    return [T(f"{cab}{_aviso_fechado(cfg)}\n\nAssim que abrirmos, é só mandar "
                              "um *oi* que a gente te atende! 😊")]

    # Com itens no carrinho o cliente precisa de uma saída TOCÁVEL para largar o
    # pedido — antes só existia a palavra "cancelar" digitada, que ninguém achava.
    if itens:
        linhas = linhas[:9] + [{"id": ID_RECOMECAR, "titulo": "🔄 Recomeçar pedido",
                                "descricao": "Esvazia o carrinho"}]
    corpo = cab + "O que você deseja?\nToque em *Ver opções* para escolher."
    return [lista(corpo, "Ver opções", linhas)]

def _entrar_menu(sessao, perfil=None) -> list[str]:
    cliente = _cliente(sessao)
    return _avisos_promo(cliente, perfil) + _tela_menu(sessao, perfil)


def _preco_proteina(cfg, produto, peso_g):
    custom = produto.preco_proteina_custom(peso_g) if produto else None
    return custom if custom is not None else cfg.preco_proteina(peso_g)



def _tela_peso(sessao, modo, produto=None, perfil=None) -> list:
    cfg = ConfiguracaoLoja.get()
    sessao.estado_atual = SessaoBot.Estado.ESCOLHENDO_PESO
    cliente = _cliente(sessao)
    encomenda = bool(sessao.carrinho_json.get("encomenda"))
    tabela = _get_tabela_pesos(modo, encomenda)
    linhas = []

    if modo == ItemPedido.Modo.COMPLETA:
        titulo = mensagem("MONTAR_REFEICAO", cliente, perfil=perfil)
        if encomenda:
            titulo = "📦 " + titulo + " (Encomenda - Mínimo 1kg)"
        for k, g in tabela.items():
            linhas.append(
                {
                    "id": k,
                    "titulo": f"{g}g",
                    "descricao": f"{_moeda(cfg.preco_completa(g))}, até {cfg.lim_acomp(g)} acomp.",
                }
            )
    else:
        nome = f" — {produto.nome}" if produto else ""
        titulo = f"Grandes porções{nome}"
        if encomenda:
            titulo = "📦 " + titulo + " (Encomenda - Mínimo 1kg)"
        for k, g in tabela.items():
            preco = _moeda(cfg.preco_proteina(g) if modo == ItemPedido.Modo.PROTEINA else cfg.preco_guarnicao(g))
            linhas.append(
                {
                    "id": k,
                    "titulo": f"{g}g",
                    "descricao": preco,
                }
            )
    _set_menu(sessao, {k: g for k, g in tabela.items()})
    return [lista(titulo, "Escolher peso", linhas + [dict(LINHA_VOLTAR)])]


def _tela_tipo_grande_porcao(sessao, perfil=None) -> list:
    sessao.estado_atual = SessaoBot.Estado.ESCOLHENDO_TIPO_GRANDE_PORCAO
    _set_menu(sessao, {"1": "proteina", "2": "guarnicao"})
    cliente = _cliente(sessao)
    linhas = [
        {"id": "1", "titulo": mensagem("BTN_TIPO_PROTEINA", cliente, perfil)},
        {"id": "2", "titulo": mensagem("BTN_TIPO_GUARNICAO", cliente, perfil)},
    ]
    return [lista("Você deseja uma grande porção de Proteína ou Guarnição/Acompanhamento?", "Ver opções",
                  linhas + [dict(LINHA_VOLTAR)])]


def _tela_proteinas(sessao, perfil=None) -> list:
    encomenda = sessao.carrinho_json.get("encomenda", {}).get("data") if sessao.carrinho_json.get("encomenda") else None
    proteinas = _disponiveis(Categoria.Tipo.PROTEINA, encomenda)
    if not proteinas:
        return [T("No momento não há proteínas disponíveis.")] + _tela_menu(sessao)
    sessao.estado_atual = SessaoBot.Estado.ESCOLHENDO_ITENS
    rows, mapa = _rows_produtos(proteinas, max_rows=MAX_ACOMP_LISTADOS)
    _set_menu(sessao, mapa)
    _marcar_tela(sessao, "proteinas")
    prefixo = mensagem("ESCOLHER_PROTEINA", _cliente(sessao), perfil=perfil)
    return [lista_paginada(prefixo, "Ver proteínas", rows, _pagina(sessao, "proteinas"),
                           fixas=[dict(LINHA_VOLTAR)])]


def _tela_guarnicoes(sessao, perfil=None) -> list:
    encomenda = sessao.carrinho_json.get("encomenda", {}).get("data") if sessao.carrinho_json.get("encomenda") else None
    acomps = _disponiveis(Categoria.Tipo.ACOMPANHAMENTO, encomenda)
    if not acomps:
        return [T("No momento não há guarnições disponíveis.")] + _tela_menu(sessao)
    sessao.estado_atual = SessaoBot.Estado.ESCOLHENDO_ITENS
    rows, mapa = _rows_produtos(acomps, max_rows=MAX_ACOMP_LISTADOS)
    _set_menu(sessao, mapa)
    _marcar_tela(sessao, "guarnicoes")
    prefixo = "Opções de Guarnição/Acompanhamento. Qual você deseja?"
    return [lista_paginada(prefixo, "Ver guarnições", rows, _pagina(sessao, "guarnicoes"))]


def _tela_acompanhamentos(sessao, perfil=None) -> list:
    cfg = ConfiguracaoLoja.get()
    m = sessao.carrinho_json.get("montagem", {})
    if not m:
        sessao.estado_atual = SessaoBot.Estado.MENU_PRINCIPAL
        return ["Ocorreu um erro com o seu pedido. Por favor, recomece."] + _tela_menu(sessao)
    peso = m.get("peso_g", 0)
    lim = cfg.lim_acomp(peso)
    encomenda = sessao.carrinho_json.get("encomenda", {}).get("data") if sessao.carrinho_json.get("encomenda") else None
    acomps = _disponiveis(Categoria.Tipo.ACOMPANHAMENTO, encomenda)
    sessao.estado_atual = SessaoBot.Estado.MONTANDO_PRATO
    ja_ids = m.get("acompanhamentos") or []
    # Numeração estável durante toda a montagem: o mapa cobre o cardápio inteiro e
    # apenas as linhas já escolhidas somem da tela. Assim "7" continua sendo o mesmo
    # prato se o cliente responder olhando uma mensagem anterior — e repetir um item
    # já escolhido vira um no-op, não a escolha errada.
    rows, mapa = _rows_produtos(acomps, max_rows=MAX_ACOMP_LISTADOS)
    opcoes = [
        {"id": r["id"], "titulo": r["titulo"], **({"descricao": r["descricao"]} if r.get("descricao") else {})}
        for r in rows if mapa[r["id"]] not in ja_ids
    ]
    por_id = {p.id: p.nome for p in acomps}
    ja_nomes = [por_id[i] for i in ja_ids if i in por_id]
    prefixo = mensagem("ESCOLHER_ACOMPANHAMENTOS", _cliente(sessao), perfil=perfil, lim=lim)
    corpo = prefixo
    msg, mapa, token = montar_tela_acompanhamentos(
        corpo, opcoes, mapa, lim, minimo=1, escolhidos=ja_nomes,
        pagina=int(m.get("acomp_pagina") or 0), forcar_lista=bool(sessao.carrinho_json.get("_sem_flow")),
    )
    _set_menu(sessao, mapa)
    if token:
        sessao.carrinho_json.setdefault("_flow", {})["acom_token"] = token
    return [msg]
def _parse_horario(texto: str):
    import re
    texto = texto.lower().strip()
    if "meio dia" in texto or "meio-dia" in texto: return 12, 0
    if "meia noite" in texto or "meia-noite" in texto: return 0, 0
    
    palavras = {"uma": 1, "um": 1, "duas": 2, "dois": 2, "tres": 3, "três": 3, "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8, "nove": 9, "dez": 10, "onze": 11}
    for p, v in palavras.items():
        if re.search(r'\b' + p + r'\b', texto):
            texto = re.sub(r'\b' + p + r'\b', str(v), texto)

    match = re.search(r"(\d{1,2})(?:[^\d]+(\d{2}))?|(\d{1,2})", texto)
    if match:
        if match.group(3):
            hora = int(match.group(3))
            minuto = 0
        else:
            hora = int(match.group(1))
            minuto = int(match.group(2)) if match.group(2) else 0
            
        if "tarde" in texto and 1 <= hora <= 11:
            hora += 12
        elif "noite" in texto and 1 <= hora <= 11:
            hora += 12
        return hora, minuto
    return None, None


def _tela_confirmacao(sessao, perfil=None) -> list:
    m = sessao.carrinho_json["montagem"]
    prot = Produto.objects.filter(id=m.get("produto_id")).first()
    prot_nome = prot.nome if prot else "Proteína"
    ids = m.get("acompanhamentos") or []
    nomes_ac = []
    if ids:
        por_id = {p.id: p.nome for p in Produto.objects.filter(id__in=ids)}
        nomes_ac = [por_id[i] for i in ids if i in por_id]
    sessao.estado_atual = SessaoBot.Estado.CONFIRMANDO_ITEM
    _set_menu(sessao, {})
    linhas = [f"🍽️ Confira seu prato ({m.get('peso_g')}g):", f"• Proteína: {prot_nome}"]
    if nomes_ac:
        linhas.append("• Acompanhamentos: " + ", ".join(nomes_ac))
    corpo = "\n".join(linhas)
    cliente = _cliente(sessao)
    return [
        botoes(
            corpo,
            [
                {"id": "1", "titulo": mensagem("BTN_CONFIRMAR_SIM", cliente, perfil)},
                {"id": "2", "titulo": mensagem("BTN_CONFIRMAR_CORRIGIR", cliente, perfil)},
            ],
        )
    ]


def _resumo_texto(sessao, perfil=None) -> str:
    """Descritivo completo do pedido, para o cliente conferir antes de fechar."""
    itens = sessao.carrinho_json.get("itens") or []
    cfg = ConfiguracaoLoja.get()
    tipo = sessao.carrinho_json.get("tipo_entrega", Pedido.TipoEntrega.ENTREGA)
    linhas = [mensagem("RESUMO_CARRINHO", _cliente(sessao), perfil=perfil), "", "🛒 *Seu pedido:*"]
    for it in itens:
        linhas.append(_linha_item_carrinho(it))

    produtos = sum(Decimal(str(i["subtotal"])) for i in itens)
    taxa = _taxa_entrega(sessao, cfg)
    linhas.append("")
    if tipo == Pedido.TipoEntrega.RETIRADA:
        # Para o lojista "na loja" seria a loja dele: diz onde é de verdade.
        linhas.append("🏬 *Retirada aqui no restaurante*" if _e_lojista(sessao)
                      else "🏬 *Retirada na loja*")
    elif _e_lojista(sessao):
        loj = sessao.carrinho_json.get("lojista") or {}
        linhas.append("🏬 *Entrega na sua loja*")
        linhas.append(f"📍 {loj.get('ponto_nome', '')} · {loj.get('loja', '')}".rstrip(" ·"))
    else:
        linhas.append("🛵 *Entrega em domicílio*")
        end = (sessao.carrinho_json.get("endereco") or {})
        if end.get("rua"):
            linhas.append(f"📍 {end['rua']}")
    enc = sessao.carrinho_json.get("encomenda") or {}
    if enc.get("data"):
        linhas.append(f"📅 Encomenda para {enc['data']}")
    linhas.append(f"Produtos: {_moeda(produtos)}")
    if taxa > 0:
        linhas.append(f"Taxa de entrega: {_moeda(taxa)}")
    linhas.append(f"*Total: {_moeda(produtos + taxa)}*")
    return "\n".join(linhas)


def _tela_resumo_carrinho(sessao, perfil=None) -> list:
    """Última conferência antes de fechar: o cliente confirma ou corrige."""
    if not (sessao.carrinho_json.get("itens") or []):
        sessao.estado_atual = SessaoBot.Estado.MENU_PRINCIPAL
        return _com_aviso(["Seu carrinho está vazio."], _menu_do_canal(sessao, perfil))
    aviso_horario = _ajustar_entrega_lojista(sessao, ConfiguracaoLoja.get())
    sessao.estado_atual = SessaoBot.Estado.RESUMO_CARRINHO
    _set_menu(sessao, {})
    # A forma de pagamento entra aqui: o WhatsApp aceita 3 botões, então confirmar e
    # pagar viram um passo só — uma mensagem a menos por pedido.
    tipo = sessao.carrinho_json.get("tipo_entrega", Pedido.TipoEntrega.ENTREGA)
    onde = "retirada" if tipo == Pedido.TipoEntrega.RETIRADA else "entrega"
    if getattr(ConfiguracaoLoja.get(), "exigir_pagamento", True):
        opcoes = [
            {"id": "pag_pix", "titulo": "Pagar com Pix"},
            {"id": "pag_cartao", "titulo": f"Cartão na {onde}"},
            {"id": "corrigir", "titulo": "Corrigir"},
        ]
    else:
        opcoes = [
            {"id": "confirmar", "titulo": "Confirmar pedido"},
            {"id": "corrigir", "titulo": "Corrigir"},
        ]
    corpo = _resumo_texto(sessao, perfil)
    if aviso_horario:
        corpo = f"{aviso_horario}\n\n{corpo}"
    return [botoes(corpo, opcoes)]


def _tela_corrigir(sessao, perfil=None) -> list:
    """Etapa de correção: toca no item para tirar, ou volta a adicionar."""
    itens = sessao.carrinho_json.get("itens") or []
    if not itens:
        sessao.estado_atual = SessaoBot.Estado.MENU_PRINCIPAL
        return _com_aviso(["Seu pedido ficou vazio."], _menu_do_canal(sessao, perfil))
    sessao.estado_atual = SessaoBot.Estado.CORRIGINDO_PEDIDO
    _set_menu(sessao, {})
    linhas = []
    for i, it in enumerate(itens[:8]):
        prod = Produto.objects.filter(id=it.get("produto_id")).first()
        nome = prod.nome if prod else "Item"
        peso = f" {it.get('peso_g')}g" if it.get("peso_g") else ""
        linhas.append({
            "id": f"rm:{i}",
            "titulo": f"❌ {nome}{peso}",
            "descricao": f"Tirar do pedido — {_moeda(it.get('subtotal', '0'))}",
        })
    linhas.append({"id": "adicionar", "titulo": "➕ Adicionar mais", "descricao": "Voltar ao cardápio"})
    linhas.append({"id": "voltar_resumo", "titulo": "↩️ Voltar ao resumo", "descricao": "Sem mudar nada"})
    corpo = "O que você quer corrigir?\nToque no item para tirar do pedido."
    return [lista(corpo, "Ver itens", linhas)]


def _tela_perguntar_adicionar(sessao, perfil=None) -> list:
    # O lojista tem menu próprio: cair aqui ofereceria "montar refeição por peso",
    # que não existe no caminho dele. Vale para todas as entradas desta tela.
    if _e_lojista(sessao):
        return _tela_menu_lojista(sessao, perfil)
    sessao.estado_atual = SessaoBot.Estado.PERGUNTANDO_ADICIONAR
    cliente = _cliente(sessao)
    # Sempre manda para o cardápio completo. Antes, quem tinha pedido uma grande
    # porção só recebia "outra grande porção" e ficava preso naquela categoria.
    _set_menu(sessao, {"bebida": "bebida", "sobremesa": "sobremesa",
                       "refeicao": "menu", "fechar": "fechar"})
    linhas = [
        {"id": "refeicao", "titulo": mensagem("BTN_ADD_REFEICAO", cliente, perfil),
         "descricao": mensagem("DESC_ADD_REFEICAO", cliente, perfil)},
        {"id": "bebida", "titulo": mensagem("BTN_ADD_BEBIDA", cliente, perfil),
         "descricao": mensagem("DESC_ADD_BEBIDA", cliente, perfil)},
        {"id": "sobremesa", "titulo": mensagem("BTN_ADD_SOBREMESA", cliente, perfil),
         "descricao": mensagem("DESC_ADD_SOBREMESA", cliente, perfil)},
        {"id": "fechar", "titulo": mensagem("BTN_ADD_FECHAR", cliente, perfil),
         "descricao": mensagem("DESC_ADD_FECHAR", cliente, perfil)},
    ]
    corpo = mensagem("PERGUNTAR_ADICIONAR", cliente, perfil=perfil)
    return [lista(corpo, "Ver opções", linhas)]


def _tela_lista_extra(sessao, tipo: str, titulo: str) -> list:
    produtos = _disponiveis(tipo)
    if not produtos:
        return [T(f"No momento não há {titulo.lower()} disponíveis.")] + _tela_perguntar_adicionar(sessao)
    sessao.estado_atual = SessaoBot.Estado.OFERTA_BEBIDA
    sessao.carrinho_json["_extra_tipo"] = tipo
    rows, mapa = _rows_produtos(produtos, com_preco=True, cliente=_cliente(sessao),
                                max_rows=MAX_ACOMP_LISTADOS)
    mapa["voltar"] = "voltar"
    _set_menu(sessao, mapa)
    _marcar_tela(sessao, "extra")
    voltar = [{"id": "voltar", "titulo": "Voltar", "descricao": "Sem adicionar"}]
    return [lista_paginada(f"Escolha {titulo.lower()}:", "Ver opções", rows,
                           _pagina(sessao, "extra"), fixas=voltar)]


def _com_aviso(avisos: list, tela: list) -> list:
    """Prefixa avisos no corpo da primeira tela interativa, em vez de mandar soltos.

    Cada mensagem avulsa vira uma mensagem de serviço cobrada pela Meta a partir de
    01/10/2026; juntar não muda o que o cliente lê.
    """
    avisos = [a for a in avisos if a]
    if not avisos:
        return tela
    for i, m in enumerate(tela):
        if isinstance(m, dict) and m.get("corpo"):
            # A tela já traz o aviso (ex.: "estamos fechados"): não repete.
            avisos = [a for a in avisos if a not in m["corpo"]]
            if not avisos:
                return tela
            tela = list(tela)
            tela[i] = dict(m)
            tela[i]["corpo"] = "\n".join(avisos) + "\n\n" + m["corpo"]
            return tela
    return avisos + tela


def _pos_item_adicionado(sessao, msgs: list, perfil=None) -> list:
    """Costura o "Adicionado: X" no topo da próxima tela em vez de mandar solto.

    Cada mensagem avulsa custa uma mensagem de serviço na Meta; juntando, o cliente
    recebe a mesma informação em uma só.
    """
    return _com_aviso([m for m in msgs if isinstance(m, str)],
                      _tela_perguntar_adicionar(sessao, perfil))



_DIAS_CURTOS = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]


def _horario_disponibilidade(tipo) -> str:
    """Frase com os horários em que uma categoria fica no ar, lida da agenda.

    Sai do banco (e não chumbada) para continuar certa quando o restaurante mexer
    nos cardápios pelo admin.
    """
    janelas: dict[tuple, set] = {}
    produtos = Produto.objects.filter(
        categoria__tipo=tipo, ativo=True, categoria__ativa=True
    ).prefetch_related("cardapios__agenda")
    for prod in produtos:
        for card in prod.cardapios.all():
            if not card.ativo:
                continue
            for linha in card.agenda.all():
                chave = (linha.hora_inicio, linha.hora_fim)
                janelas.setdefault(chave, set()).add(linha.dia_semana)
    if not janelas:
        return ""

    partes = []
    for (ini, fim), dias in sorted(janelas.items()):
        ordenados = sorted(dias)
        # Sequência corrida vira "segunda a sábado"; senão lista os dias.
        if len(ordenados) > 2 and ordenados == list(range(ordenados[0], ordenados[-1] + 1)):
            quando = f"{_DIAS_CURTOS[ordenados[0]]} a {_DIAS_CURTOS[ordenados[-1]]}"
        elif len(ordenados) == 1:
            quando = _DIAS_CURTOS[ordenados[0]]
        else:
            nomes = [_DIAS_CURTOS[d] for d in ordenados]
            quando = ", ".join(nomes[:-1]) + f" e {nomes[-1]}"
        partes.append(f"{quando}, das {ini:%H:%M} às {fim:%H:%M}")
    return "; ".join(partes)


def _tela_categoria(sessao, tipo, titulo) -> list:
    produtos = _disponiveis(tipo)
    if not produtos:
        quando = _horario_disponibilidade(tipo)
        aviso = f"No momento não há {titulo.lower()} disponíveis."
        if quando:
            aviso += f"\n🕒 Servimos {titulo.lower()} {quando}."
        return _com_aviso([aviso], _menu_do_canal(sessao))
    sessao.estado_atual = SessaoBot.Estado.ESCOLHENDO_FIXO
    sessao.carrinho_json["_ultimo_tipo_fixo"] = {"tipo": tipo, "titulo": titulo}
    rows, mapa = _rows_produtos(produtos, com_preco=True, cliente=_cliente(sessao),
                                max_rows=MAX_ACOMP_LISTADOS)
    _set_menu(sessao, mapa)
    _marcar_tela(sessao, "categoria")
    return [lista_paginada(f"{titulo}:", "Ver itens", rows, _pagina(sessao, "categoria"),
                           fixas=[dict(LINHA_VOLTAR)])]


def _tela_faixas(sessao, produto) -> list:
    sessao.carrinho_json["fixo"] = {"produto_id": produto.id}
    sessao.estado_atual = SessaoBot.Estado.ESCOLHENDO_FAIXA
    faixas = list(produto.faixas.all())
    mapa = {str(i): f.id for i, f in enumerate(faixas, start=1)}
    _set_menu(sessao, mapa)
    linhas = [
        {"id": str(i), "titulo": f.rotulo, "descricao": _moeda(f.preco)}
        for i, f in enumerate(faixas, start=1)
    ]
    corpo = f"{produto.nome} — escolha o tamanho:"
    return [lista(corpo, "Tamanhos", linhas + [dict(LINHA_VOLTAR)])]

def _finalizar_completa(sessao) -> list[str]:
    cfg = ConfiguracaoLoja.get()
    m = sessao.carrinho_json["montagem"]
    preco = cfg.preco_completa(m["peso_g"])
    produto_id = m["produto_id"]
    sessao.carrinho_json["itens"].append({
        "modo": ItemPedido.Modo.COMPLETA, "produto_id": produto_id, "peso_g": m["peso_g"],
        "variacao": f"{m['peso_g']}g", "acompanhamentos": list(m["acompanhamentos"]),
        "preco_unitario": str(preco), "quantidade": 1, "subtotal": str(preco),
    })
    sessao.carrinho_json["montagem"] = {}
    prot = Produto.objects.get(id=produto_id)
    return [f"✅ Adicionado: {prot.nome} {m['peso_g']}g — {_moeda(preco)}"]


def _finalizar_grande_porcao(sessao) -> list[str]:
    cfg = ConfiguracaoLoja.get()
    m = sessao.carrinho_json["montagem"]
    modo = m.get("modo", ItemPedido.Modo.PROTEINA)
    prot = Produto.objects.get(id=m["produto_id"])
    if modo == ItemPedido.Modo.PROTEINA:
        preco = _preco_proteina(cfg, prot, m["peso_g"])
        tipo_nome = "só proteína"
    else:
        preco = cfg.preco_guarnicao(m["peso_g"])
        tipo_nome = "só guarnição"
    sessao.carrinho_json["itens"].append({
        "modo": modo, "produto_id": m["produto_id"], "peso_g": m["peso_g"],
        "variacao": f"{m['peso_g']}g", "acompanhamentos": [],
        "preco_unitario": str(preco), "quantidade": 1, "subtotal": str(preco),
    })
    sessao.carrinho_json["montagem"] = {}
    return [f"✅ Adicionado: {prot.nome} {m['peso_g']}g ({tipo_nome}) — {_moeda(preco)}"]


def _add_unidade(sessao, produto) -> list[str]:
    preco = preco_para(produto, _cliente(sessao))
    sessao.carrinho_json["itens"].append({
        "modo": ItemPedido.Modo.FIXO, "produto_id": produto.id, "peso_g": None, "variacao": "",
        "acompanhamentos": [], "preco_unitario": str(preco), "quantidade": 1, "subtotal": str(preco),
    })
    return [f"✅ Adicionado: {produto.nome} — {_moeda(preco)}"]


def _add_faixa(sessao, faixa) -> list[str]:
    sessao.carrinho_json["itens"].append({
        "modo": ItemPedido.Modo.FIXO, "produto_id": faixa.produto_id, "peso_g": None,
        "variacao": faixa.rotulo, "acompanhamentos": [],
        "preco_unitario": str(faixa.preco), "quantidade": 1, "subtotal": str(faixa.preco),
    })
    sessao.carrinho_json["fixo"] = {}
    return [f"✅ Adicionado: {faixa.produto.nome} ({faixa.rotulo}) — {_moeda(faixa.preco)}"]


def _checkout(sessao, perfil=None):
    itens = sessao.carrinho_json["itens"]
    if not itens:
        return None, _com_aviso(["Seu carrinho está vazio."], _menu_do_canal(sessao))

    validos, removidos = [], []
    for it in itens:
        prod = Produto.objects.filter(id=it["produto_id"]).first()
        if prod and prod.disponivel_agora:
            validos.append(it)
        else:
            removidos.append(prod.nome if prod else "item")
    avisos = []
    if removidos:
        avisos.append("⚠️ Estes itens acabaram e saíram do pedido: " + ", ".join(removidos) + ".")
    if not validos:
        sessao.carrinho_json["itens"] = []
        return None, _com_aviso(avisos + ["Seu pedido ficou sem itens. 😕"], _menu_do_canal(sessao))
    sessao.carrinho_json["itens"] = validos
    itens = validos

    cfg = ConfiguracaoLoja.get()
    cliente, _ = Cliente.objects.get_or_create(telefone=sessao.telefone)
    end = sessao.carrinho_json.get("endereco", {})
    tipo_entrega = sessao.carrinho_json.get("tipo_entrega", Pedido.TipoEntrega.ENTREGA)
    
    data_enc = (sessao.carrinho_json.get("encomenda") or {}).get("data")
    hora_enc = (sessao.carrinho_json.get("encomenda") or {}).get("hora")
    data_obj = None
    hora_obj = None
    if data_enc:
        from datetime import date, time
        try:
            data_obj = date.fromisoformat(data_enc[:10])
            if hora_enc:
                hora_obj = time.fromisoformat(hora_enc)
        except ValueError:
            pass

    taxa = _taxa_entrega(sessao, cfg)

    # Sem exigir pagamento o pedido nunca ficaria pago e travaria em AGUARDANDO_-
    # PAGAMENTO para sempre: entra direto em PREPARANDO. Com pagamento exigido vale o
    # "imprimir ao fechar" (cozinha comeca antes) ou espera a confirmacao do Pix.
    exigir_pagamento = getattr(cfg, "exigir_pagamento", True)
    forma = sessao.carrinho_json.get("forma_pagamento") or Pedido.FormaPagamento.PIX
    # No cartão o cliente paga na porta: não há Pix a esperar, o pedido já vai para a
    # cozinha e a comanda sai na hora.
    cobra_pix = exigir_pagamento and forma == Pedido.FormaPagamento.PIX
    status_inicial = (
        Pedido.Status.PREPARANDO
        if (not cobra_pix or getattr(cfg, "imprimir_ao_fechar", True))
        else Pedido.Status.AGUARDANDO_PAGAMENTO
    )
    # No lojista o destino é uma loja de shopping, não uma rua: os campos de
    # endereço ficam vazios de propósito e o caminho vai em ponto_lojista/loja.
    lojista = sessao.carrinho_json.get("lojista") or {}
    e_lojista = _e_lojista(sessao)
    tem_endereco = tipo_entrega == Pedido.TipoEntrega.ENTREGA and not e_lojista
    pedido = Pedido.objects.create(
        cliente=cliente, status=status_inicial, forma_pagamento=forma,
        endereco_entrega=end.get("rua", "") if tem_endereco else "",
        bairro=end.get("bairro", "") if tem_endereco else "",
        cep=end.get("cep", "") if tem_endereco else "",
        taxa_entrega=taxa,
        data_agendada=data_obj,
        hora_agendada=hora_obj,
        tipo_entrega=tipo_entrega,
        canal=Pedido.Canal.LOJISTA if e_lojista else Pedido.Canal.CLIENTE,
        ponto_lojista_id=lojista.get("ponto_id") if e_lojista else None,
        loja_lojista=lojista.get("loja", "") if e_lojista else "",
    )
    for it in itens:
        item = ItemPedido.objects.create(
            pedido=pedido, modo=it["modo"], produto_id=it["produto_id"], peso_g=it["peso_g"],
            variacao=it.get("variacao", ""), quantidade=it["quantidade"],
            preco_unitario=Decimal(it["preco_unitario"]),
        )
        for ac_id in it["acompanhamentos"]:
            ac = Produto.objects.get(id=ac_id)
            ItemAcompanhamento.objects.create(item_pedido=item, produto=ac, preco_adicional=ac.preco)
    pedido.recalcular_total()
    pedido.save(update_fields=["valor_total"])
    # Sem cobranca nao ha o que aguardar: a conversa volta ao menu, senao o cliente
    # fica preso no "estamos aguardando o pagamento" sem nunca sair de la.
    sessao.estado_atual = (
        SessaoBot.Estado.AGUARDANDO_PAGAMENTO if cobra_pix
        else SessaoBot.Estado.MENU_PRINCIPAL
    )
    sessao.carrinho_json = _carrinho_vazio()

    produtos = pedido.valor_total
    taxa = pedido.taxa_entrega
    total = (produtos + taxa).quantize(CENTAVO, rounding=ROUND_HALF_UP)
    if getattr(cfg, "imprimir_ao_fechar", True):
        linhas = [f"Pedido #{pedido.pk} recebido! Já vamos preparar 🍽️"]
    else:
        linhas = [f"Pedido #{pedido.pk} confirmado! 🧾"]
    if pedido.data_agendada:
        hora_str = f" às {pedido.hora_agendada.strftime('%H:%M')}" if pedido.hora_agendada else ""
        linhas.append(f"📅 Encomenda para {pedido.data_agendada.strftime('%d/%m/%Y')}{hora_str}")
        
    if pedido.tipo_entrega == Pedido.TipoEntrega.RETIRADA:
        linhas.append("🏬 Método: Retirada aqui no restaurante" if pedido.canal == Pedido.Canal.LOJISTA
                      else "🏬 Método: Retirada na loja")
        linhas.append(f"Produtos: {_moeda(produtos)}")
    else:
        linhas.append("🛵 Método: Entrega em domicílio")
        linhas.append(f"Produtos: {_moeda(produtos)}")
        if taxa > 0:
            # Taxa entra no Pix; a loja repassa ao entregador.
            linhas.append(f"Taxa de entrega: {_moeda(taxa)}")
    linhas.append(f"Total: {_moeda(total)}")
    linhas.append("")
    onde = "na retirada" if pedido.tipo_entrega == Pedido.TipoEntrega.RETIRADA else "na entrega"
    if cobra_pix:
        linhas.append(f"💳 Agora pague os *{_moeda(total)}* do pedido pelo Pix. Gerando seu Pix...")
    elif forma == Pedido.FormaPagamento.CARTAO:
        linhas.append(f"💳 Pagamento: *cartão {onde}* — a maquininha vai junto.")
        linhas.append(f"Valor a pagar: *{_moeda(total)}*")
        linhas.append("Já estamos preparando! 🍽️")
    else:
        linhas.append(f"✅ Pedido confirmado! Os *{_moeda(total)}* são combinados direto com a loja.")
        linhas.append("Já estamos preparando! 🍽️")
    # So o Pix devolve id de checkout: e ele que dispara a geracao da cobranca.
    return (pedido.pk if cobra_pix else None), avisos + ["\n".join(linhas)]


def _tela_forma_pagamento(sessao, perfil=None) -> list:
    """Pix agora ou cartão na entrega. No cartão o pedido já vai para a cozinha."""
    sessao.estado_atual = SessaoBot.Estado.ESCOLHENDO_PAGAMENTO
    _set_menu(sessao, {})
    cfg = ConfiguracaoLoja.get()
    itens = sessao.carrinho_json.get("itens") or []
    produtos = sum(Decimal(str(i["subtotal"])) for i in itens)
    tipo = sessao.carrinho_json.get("tipo_entrega", Pedido.TipoEntrega.ENTREGA)
    taxa = _taxa_entrega(sessao, cfg)
    onde = "na retirada" if tipo == Pedido.TipoEntrega.RETIRADA else "na entrega"
    corpo = (
        f"{mensagem('ESCOLHER_PAGAMENTO', _cliente(sessao), perfil=perfil)}\n"
        f"Total: *{_moeda(produtos + taxa)}*"
    )
    return [
        botoes(
            corpo,
            [
                {"id": "pag_cartao", "titulo": f"Cartão {onde}"},
                {"id": "pag_pix", "titulo": "Pix agora"},
            ],
        )
    ]


def _iniciar_fechamento(sessao, perfil=None):
    if not sessao.carrinho_json.get("itens"):
        return None, _com_aviso(["Seu carrinho está vazio."], _menu_do_canal(sessao))

    # O lojista viu o resumo às 16:59 com entrega e tocou "Pagar" às 17:01: o pedido
    # vira retirada, e ele precisa ver isso (e o novo total) antes de pagar.
    if _e_lojista(sessao):
        cfg_h = ConfiguracaoLoja.get()
        antes = sessao.carrinho_json.get("tipo_entrega")
        _ajustar_entrega_lojista(sessao, cfg_h)
        if sessao.carrinho_json.get("tipo_entrega") != antes:
            tela = _tela_resumo_carrinho(sessao, perfil)
            if sessao.carrinho_json.get("tipo_entrega") == Pedido.TipoEntrega.RETIRADA:
                tela = _com_aviso([_aviso_retirada_lojista(cfg_h)], tela)
            return None, tela

    # Endereço primeiro, forma de pagamento depois: é a ordem que o cliente espera.
    # O lojista já informou shopping e loja — pedir rua a ele travaria o pedido,
    # porque endereço de rua ele não tem para dar.
    tipo = sessao.carrinho_json.get("tipo_entrega", Pedido.TipoEntrega.ENTREGA)
    if tipo == Pedido.TipoEntrega.ENTREGA and not _e_lojista(sessao):
        end = sessao.carrinho_json.get("endereco") or {}
        if not end.get("rua"):
            sessao.estado_atual = SessaoBot.Estado.PEDINDO_ENDERECO_COMPLETO
            return None, [mensagem("PEDIR_ENDERECO_COMPLETO", _cliente(sessao), perfil=perfil)]

    # Sem cobrança configurada não há o que escolher; senão pergunta Pix ou cartão.
    if (getattr(ConfiguracaoLoja.get(), "exigir_pagamento", True)
            and not sessao.carrinho_json.get("forma_pagamento")):
        return None, _tela_forma_pagamento(sessao, perfil)

    return _checkout(sessao, perfil)


_fechar_pedido = _iniciar_fechamento


def _parse_selecoes(texto: str) -> list[str]:
    partes = [p.strip() for p in texto.replace(";", ",").split(",")]
    return [p for p in partes if p]



def _adicionar_acompanhamentos(sessao, selecoes: list[str], cfg, perfil=None) -> list:
    m = sessao.carrinho_json.get("montagem", {})
    if not m:
        sessao.estado_atual = SessaoBot.Estado.MENU_PRINCIPAL
        return ["Sua sessão expirou ou ocorreu um erro. Vamos recomeçar."] + _tela_menu(sessao)
        
    lim = cfg.lim_acomp(m.get("peso_g", 0))
    escolhidos = m.setdefault("acompanhamentos", [])
    erros = []

    for sel in selecoes:
        low = sel.lower()
        nao_quer = _normalizar(sel) in _SEM_ACOMP or _normalizar(sel).startswith("sem acomp")
        if sel == "pronto" or low in _PRONTO or sel == "0" or (nao_quer and escolhidos):
            if len(escolhidos) < 1:
                return [T("Escolha pelo menos 1 acompanhamento antes de continuar.")] + _tela_acompanhamentos(
                    sessao, perfil
                )
            return _tela_confirmacao(sessao)
        if nao_quer:
            # "Sem acompanhamento" recebia "Opção inválida" e a cliente desistiu.
            # A refeição montada exige 1; só a proteína existe em Grandes porções.
            return [T("A refeição montada vem com pelo menos *1 acompanhamento* 🙂\n\n"
                      "Se quiser *só a proteína*, toque em *↩️ Voltar ao menu* e escolha "
                      "*Grandes porções → Proteína*.")] + _tela_acompanhamentos(sessao, perfil)
        pid = _resolver(sessao, sel)
        if not pid:
            erros.append(f"Não achei \"{sel[:40]}\" na lista 🙂 Toque numa das opções abaixo.")
            continue
        if pid in escolhidos:
            continue
        if len(escolhidos) >= lim:
            erros.append(f"Limite de {lim} acompanhamentos atingido.")
            break
        escolhidos.append(pid)

    if len(escolhidos) >= lim:
        # Cota preenchida: segue direto, sem exigir um "pronto" do cliente. Vem antes
        # do bloco de erros porque estourar o limite ainda deixa o prato completo —
        # re-exibir a lista aqui deixava o cliente sem saída (nada mais a escolher).
        return [T(e) for e in erros] + _tela_confirmacao(sessao)
    if erros:
        return [T(e) for e in erros] + _tela_acompanhamentos(sessao, perfil)
    return _tela_acompanhamentos(sessao, perfil)


def _aplicar_acompanhamentos_multi(sessao, selecoes: list[str], cfg, perfil=None) -> list:
    m = sessao.carrinho_json["montagem"]
    lim = cfg.lim_acomp(m["peso_g"])
    # A tela só lista o que ainda falta, então parte do que já foi escolhido.
    escolhidos = list(m.get("acompanhamentos") or [])
    erros = []
    for sel in selecoes:
        pid = _resolver(sessao, sel)
        if not pid:
            erros.append(f"Opcao invalida: {sel}.")
            continue
        if pid in escolhidos:
            continue
        if len(escolhidos) >= lim:
            erros.append(f"Limite de {lim} acompanhamentos.")
            break
        escolhidos.append(pid)
    if len(escolhidos) < 1:
        return [T("Escolha pelo menos 1 acompanhamento.")] + _tela_acompanhamentos(sessao, perfil)
    if erros:
        return [T(e) for e in erros] + _tela_acompanhamentos(sessao, perfil)
    m["acompanhamentos"] = escolhidos
    return _tela_confirmacao(sessao)


# Carrinho abandonado vira lixo: o cardapio do dia e os precos mudam, e o cliente
# volta horas depois sem lembrar do que montou.
HORAS_PARA_EXPIRAR_CARRINHO = 6


def _sessao_expirada(sessao) -> bool:
    """True se a sessao ficou parada tempo demais ou virou o dia."""
    if sessao.estado_atual == SessaoBot.Estado.AGUARDANDO_PAGAMENTO:
        return False   # pedido ja fechado, esperando o Pix: nao mexe
    ultima = getattr(sessao, "atualizado_em", None)
    if not ultima:
        return False
    agora = timezone.localtime()
    ultima = timezone.localtime(ultima)
    if ultima.date() != agora.date():
        return True
    return (agora - ultima) > timedelta(hours=HORAS_PARA_EXPIRAR_CARRINHO)


# Respostas de "não entendi". A rede de segurança conta quantas vieram seguidas.
_SINAIS_NAO_ENTENDI = ("Não entendi", "Não achei", "Já te mostro o cardápio",
                       "Não consegui entender esse CEP", "Preciso do nome ou número")
_INICIO_PERGUNTA = ("quanto", "qual", "quais", "voces tem", "vcs tem", "tem ", "vocês",
                    "voces", "aceita", "entrega", "funciona", "que horas", "ate que horas")


def _texto_msg(m) -> str:
    if isinstance(m, str):
        return m
    if isinstance(m, dict):
        return str(m.get("corpo") or m.get("texto") or "")
    return ""


def link_falar_com_loja(mensagem_pronta: str) -> str:
    """wa.me do atendimento da loja, já com a mensagem escrita para o cliente só enviar."""
    from urllib.parse import quote

    cfg = ConfiguracaoLoja.get()
    numero = "".join(c for c in (cfg.whatsapp_atendimento or "") if c.isdigit())
    return f"https://wa.me/{numero}?text={quote(mensagem_pronta[:900])}"


def _texto_falar_com_loja(sessao) -> str:
    """Resposta ao "Falar com a loja": link com o contexto da conversa já escrito.

    Quem atende recebe no WhatsApp que já usa, sabendo do que se trata — sem o
    cliente ter de explicar de novo o que já montou aqui.
    """
    cfg = ConfiguracaoLoja.get()
    loja = cfg.nome_loja or "restaurante"
    c = sessao.carrinho_json or {}
    itens = c.get("itens") or []
    cep = c.get("cep_recusado")
    pergunta = c.get("_ultima_pergunta") or ""
    if cep:
        pronta = (f"Oi! Vim do WhatsApp do {loja}. Meu CEP ({cep}) não foi aceito para entrega. "
                  "Moro em: ")
    elif itens:
        linhas = [_linha_item_carrinho(i).replace("\n  └", " —") for i in itens]
        total = sum(Decimal(str(i["subtotal"])) for i in itens)
        pronta = (f"Oi! Vim do WhatsApp do {loja}. Tenho uma dúvida sobre meu pedido:\n"
                  + "\n".join(linhas) + f"\nTotal: {_moeda(total)}\n\nMinha dúvida: {pergunta}")
    elif pergunta:
        pronta = f"Oi! Vim do WhatsApp do {loja}. {pergunta}"
    else:
        pronta = f"Oi! Vim do WhatsApp do {loja} e queria falar com vocês."
    fim = ("Se preferir, continue seu pedido por aqui mesmo — ele fica guardado. 🙂" if itens
           else "Se preferir, continue por aqui mesmo. 🙂")
    return ("Para falar com a nossa equipe, toque no link abaixo 👇 Ele abre o nosso "
            "WhatsApp de atendimento com a sua mensagem já escrita, é só enviar:\n\n"
            f"{link_falar_com_loja(pronta)}\n\n{fim}")


def registrar_falha_envio(telefone: str, aviso: str):
    """Deixa a falha visível na conversa do Atendimento (antes só ia para o log do servidor)."""
    from pedidos.models import LogMensagem
    LogMensagem.objects.create(telefone=telefone, direcao=LogMensagem.Direcao.SAIDA,
                               texto=f"⚠️ {aviso}"[:2000])


def guardar_numeros(telefone: str, numeros: dict):
    """Depois de reenviar uma lista como texto, "1" passa a valer a 1ª opção."""
    s = SessaoBot.objects.filter(telefone=telefone).first()
    if s:
        s.carrinho_json = s.carrinho_json or {}
        s.carrinho_json["_numeros"] = numeros
        s.save(update_fields=["carrinho_json"])


def _rede_de_seguranca(telefone: str, texto: str, out: dict):
    """Ninguém fica rodando em círculo com o bot.

    Nas conversas reais, quem recebeu "não entendi" duas vezes seguidas foi embora,
    e perguntas ("Vocês têm lasanha?", "Qual valor da quentinha?") ficavam sem
    resposta. Na 2ª vez seguida, ou já na 1ª quando é pergunta, o bot oferece alguém
    da loja — sem tirar as opções da tela.
    """
    msgs = out.get("mensagens") or []
    sessao = SessaoBot.objects.filter(telefone=telefone).first()
    if not sessao or sessao.estado_atual == SessaoBot.Estado.ATENDIMENTO_HUMANO:
        return
    c = sessao.carrinho_json or {}
    nao_entendeu = any(_texto_msg(m).startswith(_SINAIS_NAO_ENTENDI) for m in msgs[:2])
    antes = int(c.get("_nao_entendi") or 0)
    seguidas = antes + 1 if nao_entendeu else 0
    if seguidas == antes:
        return
    c["_nao_entendi"] = seguidas
    if nao_entendeu and not _E_TOQUE_ID.match((texto or "").strip()):
        # Guarda o que a pessoa escreveu: se ela tocar "Falar com a loja", vai junto
        # no texto pronto e ela não precisa repetir a pergunta.
        c["_ultima_pergunta"] = (texto or "").strip()[:300]
    alvo = _normalizar(texto)
    pergunta = "?" in (texto or "") or alvo.startswith(_INICIO_PERGUNTA)
    ja_oferece = any(ID_ATENDENTE in str(m) for m in msgs)
    if nao_entendeu and not ja_oferece and (seguidas >= 2 or pergunta):
        msgs.append(botoes(
            "Se preferir, fale com alguém da nossa equipe. 🙂",
            [{"id": ID_ATENDENTE, "titulo": "💬 Falar com a loja"}]))
    sessao.carrinho_json = c
    sessao.save(update_fields=["carrinho_json"])


def _core(telefone: str, texto: str, nome: str, perfil_id=None) -> dict:
    s = SessaoBot.objects.filter(telefone=telefone).first()
    if s and (s.carrinho_json or {}).get("_numeros"):
        numeros = s.carrinho_json.pop("_numeros")
        s.save(update_fields=["carrinho_json"])
        texto = numeros.get((texto or "").strip(), texto)
    out = _core_fluxo(telefone, texto, nome, perfil_id)
    try:
        _rede_de_seguranca(telefone, texto, out)
    except Exception:  # a rede nunca pode derrubar a resposta principal
        import logging
        logging.getLogger(__name__).exception("Falha na rede de segurança de %s", telefone)
    return out


def _core_fluxo(telefone: str, texto: str, nome: str, perfil_id=None) -> dict:
    texto = (texto or "").strip()
    low = texto.lower()
    perfil = PerfilFluxo.objects.filter(id=perfil_id).first() if perfil_id else PerfilFluxo.ativo_atual()
    sessao, criada = SessaoBot.objects.get_or_create(telefone=telefone)
    carrinho_expirou = not criada and _sessao_expirada(sessao)
    if carrinho_expirou:
        # Carrinho parado por horas nao serve mais: preco muda, cardapio do dia muda,
        # e o cliente volta sem lembrar do que tinha montado.
        sessao.estado_atual = SessaoBot.Estado.MENU_PRINCIPAL
        sessao.carrinho_json = _carrinho_vazio()
    if not sessao.carrinho_json:
        sessao.carrinho_json = _carrinho_vazio()
    for k, v in _carrinho_vazio().items():
        sessao.carrinho_json.setdefault(k, v)
    if nome:
        Cliente.objects.update_or_create(telefone=telefone, defaults={"nome_whatsapp": nome})

    out = {"mensagens": [], "checkout_pedido_id": None}

    # Trocar o sinal da encomenda de Natal (Pix ⇄ loja). O botão traz o número da
    # encomenda e não depende da tela em que a pessoa está, nem do delivery aberto.
    from bot import ceia as _ceia
    if _ceia.e_troca_sinal(texto):
        out["mensagens"] = _ceia.trocar_sinal(sessao, texto, out)
        sessao.save()
        return out

    # Pausa: responde só o aviso e não deixa o pedido andar. Vem antes de tudo,
    # inclusive do atendimento humano, para ninguém ficar com pedido pela metade.
    #
    # Os canais fecham separado. Com só um fechado ainda não se sabe quem está
    # falando, então deixa passar até a tela "cliente ou lojista" e barra o lado
    # fechado lá — barrar antes recusaria quem o restaurante ainda quer atender.
    cfg_pausa = ConfiguracaoLoja.get()
    # Propriedade e nao o campo cru: fechamento de ontem ja nao vale, o delivery
    # reabre sozinho no dia seguinte.
    pausa_cliente = cfg_pausa.fechado_cliente
    pausa_lojista = cfg_pausa.fechado_lojista
    canal_sessao = sessao.carrinho_json.get("canal") or ""
    barrado = (
        (pausa_cliente and pausa_lojista)
        or (pausa_lojista and canal_sessao == Pedido.Canal.LOJISTA)
        or (pausa_cliente and canal_sessao == Pedido.Canal.CLIENTE)
    )
    # Encomenda de Natal e Ano Novo não depende do delivery: é retirada em outro dia,
    # então segue aberta com o delivery fechado ou de madrugada (a comanda entra na
    # fila da impressora e sai quando o PC da loja ligar).
    if barrado and cfg_pausa.ceia_aberta:
        if texto.strip() == ID_NATAL:
            sessao.carrinho_json.setdefault("canal", Pedido.Canal.CLIENTE)
            out["mensagens"] = _iniciar_ceia(sessao, perfil)
            sessao.save()
            return out
        if sessao.estado_atual == SessaoBot.Estado.CEIA and texto.strip() not in (ID_VOLTAR, ID_VER_MENU):
            barrado = False
    if barrado:
        if sessao.carrinho_json.get("itens") or sessao.carrinho_json.get("montagem"):
            sessao.carrinho_json = _carrinho_vazio()
            sessao.estado_atual = SessaoBot.Estado.MENU_PRINCIPAL
            sessao.save()
        out["mensagens"] = [_aviso_pausa(cfg_pausa)]
        return out

    if sessao.estado_atual == SessaoBot.Estado.ATENDIMENTO_HUMANO:
        # Se voltar a digitar "reiniciar", sai do atendimento humano
        if low in {"cancelar", "reiniciar", "recomeçar", "recomecar"}:
            sessao.estado_atual = SessaoBot.Estado.MENU_PRINCIPAL
            sessao.carrinho_json = _carrinho_vazio()
            out["mensagens"] = ["Atendimento humano encerrado. Pedido reiniciado."] + _saudacao(sessao, perfil)
            sessao.save()
            return out
        if texto.strip() not in _BOTOES_QUE_RETOMAM:
            return out
        # Tocar num botão do próprio bot é pedir o bot de volta. Em 12/11 uma cliente
        # tocou "Falar com a loja", ninguém respondeu, ela tocou "Finalizar pedido"
        # (R$ 102,80) e o bot ficou calado. Texto livre continua indo só para o atendente.
        sessao.estado_atual = SessaoBot.Estado.MENU_PRINCIPAL

    itens_carrinho = sessao.carrinho_json.get("itens") or []
    if low in {"cancelar", "reiniciar", "recomeçar", "recomecar"} and itens_carrinho:
        # Digitar "Cancelar" no meio da escolha quase sempre é desistir DESTA tela.
        # Apagar direto custou um pedido de R$ 136,80: a cliente só queria trocar a
        # proteína e viu o carrinho inteiro sumir. O toque em "Recomeçar" continua direto.
        total = sum(Decimal(str(i["subtotal"])) for i in itens_carrinho)
        _set_menu(sessao, {})
        out["mensagens"] = [botoes(
            f"Quer apagar o pedido todo? 🛒 {len(itens_carrinho)} item(ns) — {_moeda(total)}\n\n"
            "Se só quer desfazer a última escolha, toque em *Voltar ao menu*: o que já "
            "está no carrinho continua lá.",
            [{"id": ID_VOLTAR, "titulo": "↩️ Voltar ao menu"},
             {"id": ID_RECOMECAR, "titulo": "🗑️ Apagar tudo"}])]
        sessao.save()
        return out

    if low in {"cancelar", "reiniciar", "recomeçar", "recomecar"} or texto.strip() == ID_RECOMECAR:
        # Recomeçar é esvaziar o carrinho, não esquecer quem é a pessoa e onde ela está.
        # Antes uma lojista que só queria tirar uma quentinha teve de escolher o shopping
        # e redigitar a loja; o cliente comum tinha de redigitar o CEP.
        guardar = {k: sessao.carrinho_json.get(k)
                   for k in ("canal", "lojista", "endereco", "tipo_entrega")}
        sessao.carrinho_json = _carrinho_vazio()
        sessao.carrinho_json.update({k: v for k, v in guardar.items() if v})
        lojista_ok = _e_lojista(sessao) and (sessao.carrinho_json.get("lojista") or {}).get("loja")
        tela = (_menu_do_canal(sessao, perfil)
                if lojista_ok or _e_cliente(sessao) or _cep_validado(sessao.carrinho_json)
                else _saudacao(sessao, perfil))
        out["mensagens"] = _com_aviso(["🔄 Pedido reiniciado. Carrinho vazio."], tela)
        sessao.save()
        return out

    cfg = ConfiguracaoLoja.get()
    estado = sessao.estado_atual
    cep_ok = _cep_validado(sessao.carrinho_json)

    # Cliente pede alguém da loja: recebe o link do WhatsApp de atendimento com o
    # pedido já escrito. Antes a conversa ia para o painel e o bot se calava; ninguém
    # olhava o painel a tempo e a cliente de 12/11 perdeu um pedido de R$ 102,80.
    # O bot continua ativo aqui: se a loja demorar, ela finaliza sozinha.
    if texto.strip() == ID_ATENDENTE:
        out["mensagens"] = [T(_texto_falar_com_loja(sessao))]
        sessao.save()
        return out

    # Botões do lembrete de pedido parado (bot/lembretes.py).
    if texto.strip() == ID_LEMBRETE_FINALIZAR:
        for chave in ("montagem", "fixo", "quentinha", "_paginas"):
            sessao.carrinho_json.pop(chave, None)
        out["mensagens"] = _tela_resumo_carrinho(sessao, perfil)
        sessao.save()
        return out

    if texto.strip() == ID_LEMBRETE_DESISTIR:
        guardar = {k: sessao.carrinho_json.get(k)
                   for k in ("canal", "lojista", "endereco", "tipo_entrega")}
        sessao.carrinho_json = _carrinho_vazio()
        sessao.carrinho_json.update({k: v for k, v in guardar.items() if v})
        sessao.estado_atual = SessaoBot.Estado.MENU_PRINCIPAL
        _set_menu(sessao, {})
        out["mensagens"] = [T("Tudo bem! Esvaziei o carrinho. 🙂 "
                              "Quando quiser pedir, é só mandar um *oi*.")]
        sessao.save()
        return out

    if texto.strip() == ID_OUTRO_CEP:
        sessao.estado_atual = SessaoBot.Estado.PEDINDO_CEP
        _set_menu(sessao, {})
        out["mensagens"] = [mensagem("PEDIR_CEP", _cliente(sessao), perfil=perfil)]
        sessao.save()
        return out

    # "Voltar ao menu" de qualquer tela: desfaz só a escolha em andamento e mantém o
    # que já está no carrinho. Vem antes do despacho por estado para valer em todas
    # as telas, inclusive as que ainda vão ser criadas.
    if texto.strip() == ID_VOLTAR:
        for chave in ("montagem", "fixo", "quentinha", "_menu", "_paginas", "_depois_cep", "ceia"):
            sessao.carrinho_json.pop(chave, None)
        sessao.carrinho_json.setdefault("itens", [])
        avisos = ["↩️ Escolha desfeita."]
        if sessao.carrinho_json["itens"]:
            avisos[0] += " O que já estava no carrinho continua lá."
        # Sem CEP e sem loja ainda, o "menu" é a tela de abertura.
        lojista_ok = _e_lojista(sessao) and (sessao.carrinho_json.get("lojista") or {}).get("loja")
        if lojista_ok or _e_cliente(sessao) or _cep_validado(sessao.carrinho_json):
            tela = _menu_do_canal(sessao, perfil)
        else:
            sessao.carrinho_json.pop("canal", None)
            sessao.carrinho_json.pop("lojista", None)
            tela = _saudacao(sessao, perfil)
        out["mensagens"] = _com_aviso(avisos, tela)
        sessao.save()
        return out

    if texto.strip() == ID_VER_MENU:
        for chave in ("montagem", "fixo", "quentinha", "_menu", "_paginas", "_depois_cep", "ceia"):
            sessao.carrinho_json.pop(chave, None)
        lojista_ok = _e_lojista(sessao) and (sessao.carrinho_json.get("lojista") or {}).get("loja")
        out["mensagens"] = (_menu_do_canal(sessao, perfil)
                            if lojista_ok or _e_cliente(sessao) or _cep_validado(sessao.carrinho_json)
                            else _saudacao(sessao, perfil))
        sessao.save()
        return out

    # O lojista não tem CEP a validar: o destino dele é a loja que já informou.
    # Sem isto, todo "oi" dele voltaria para a tela de boas-vindas em looping.
    lojista_pronto = _e_lojista(sessao) and (sessao.carrinho_json.get("lojista") or {}).get("loja")

    if low in SAUDACOES and estado != SessaoBot.Estado.AGUARDANDO_PAGAMENTO:
        if lojista_pronto:
            out["mensagens"] = _tela_menu_lojista(sessao, perfil)
        elif cep_ok or _e_cliente(sessao):
            out["mensagens"] = _tela_menu(sessao)
        else:
            out["mensagens"] = _saudacao(sessao, perfil)
        sessao.save()
        return out

    if (estado == SessaoBot.Estado.MENU_PRINCIPAL and not cep_ok and not lojista_pronto
            and not _e_cliente(sessao)):
        out["mensagens"] = _saudacao(sessao, perfil)
        sessao.save()
        return out

    if estado in (SessaoBot.Estado.PEDINDO_ENDERECO, SessaoBot.Estado.PEDINDO_RUA):
        out["mensagens"] = _saudacao(sessao, perfil)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.ESCOLHENDO_PUBLICO:
        # Com um canal fechado, é aqui que a pessoa se identifica — e só agora dá
        # para dizer a ela que o lado dela está fechado.
        if low == "lojista" and pausa_lojista:
            sessao.carrinho_json["canal"] = Pedido.Canal.LOJISTA
            out["mensagens"] = [_aviso_pausa(cfg)]
        elif low == "cliente" and pausa_cliente:
            sessao.carrinho_json["canal"] = Pedido.Canal.CLIENTE
            out["mensagens"] = [_aviso_pausa(cfg)]
        elif low == "lojista":
            sessao.carrinho_json["canal"] = Pedido.Canal.LOJISTA
            sessao.carrinho_json["tipo_entrega"] = Pedido.TipoEntrega.ENTREGA
            out["mensagens"] = _tela_pontos_lojista(sessao, perfil)
        elif low == "cliente":
            # O cardápio vem antes de entrega/retirada e CEP: quem só quer reservar a
            # Ceia de Natal não precisa informar CEP, e quem vê o cardápio primeiro
            # decide antes de responder perguntas.
            sessao.carrinho_json["canal"] = Pedido.Canal.CLIENTE
            avisos = [] if cfg.esta_aberta else [_aviso_fechado(cfg)]
            out["mensagens"] = _com_aviso(avisos, _entrar_menu(sessao, perfil))
        else:
            # Na abertura a mensagem mais comum é uma pergunta ("qual o cardápio de
            # hoje?"). Responder "opção inválida" era a primeira impressão de quem chegava.
            out["mensagens"] = _com_aviso(
                ["Já te mostro o cardápio! 😊 É só tocar numa das opções abaixo para começar."],
                _saudacao(sessao, perfil))
        sessao.save()
        return out

    if estado == SessaoBot.Estado.ESCOLHENDO_PONTO:
        from pedidos.models import PontoLojista

        pid = _resolver(sessao, texto)
        ponto = PontoLojista.objects.filter(id=pid, ativo=True).first() if pid else None
        if not ponto:
            out["mensagens"] = [_ERR_LISTA] + _tela_pontos_lojista(sessao, perfil)
        else:
            anterior = sessao.carrinho_json.get("lojista") or {}
            sessao.carrinho_json["lojista"] = {"ponto_id": ponto.id, "ponto_nome": ponto.nome,
                                               "loja": ""}
            if anterior.get("retirada_pelo_horario"):
                sessao.carrinho_json["lojista"]["retirada_pelo_horario"] = True
            out["mensagens"] = _tela_pedir_loja(sessao, ponto)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.PEDINDO_LOJA:
        loja = (texto or "").strip()
        # "As opções de quentinha" virou nome de loja na comanda (28/09). Pedido de
        # cardápio sem número de loja não é endereço: pergunta de novo.
        pediu_cardapio = (not any(c.isdigit() for c in loja) and any(
            p in _normalizar(loja) for p in
            ("opcoes", "opcao", "cardapio", "quentinha", "preco", "valor", "menu", "quero ver")))
        if "?" in loja or pediu_cardapio:
            out["mensagens"] = [botoes(
                "Já te mostro o cardápio! 😊 Antes, me diga o *nome ou número da sua loja*, "
                "para o entregador levar certinho.\n_Ex.: Loja 105 — Chilli Beans_",
                [{"id": ID_VOLTAR, "titulo": "↩️ Trocar shopping"}])]
            sessao.save()
            return out
        if len(loja) < 2:
            out["mensagens"] = [T("Preciso do nome ou número da sua loja para a entrega chegar. "
                                  "_Ex.: Loja 105 — Chilli Beans_")]
            sessao.save()
            return out
        dados = sessao.carrinho_json.get("lojista") or {}
        dados["loja"] = loja[:120]
        sessao.carrinho_json["lojista"] = dados
        cabecalho = f"📍 {dados.get('ponto_nome', 'Shopping')} · {dados['loja']}"
        out["mensagens"] = _com_aviso([cabecalho], _tela_menu_lojista(sessao, perfil))
        sessao.save()
        return out

    if estado == SessaoBot.Estado.LOJISTA_MENU:
        if not cfg.esta_aberta:
            # Sem "opção inválida": ele não errou, a loja é que está fechada.
            out["mensagens"] = _tela_menu_lojista(sessao, perfil)
            sessao.save()
            return out
        if low == "quentinha":
            out["mensagens"] = _tela_quentinha_proteina(sessao, perfil)
        elif low == "sanduiche":
            out["mensagens"] = _tela_categoria(sessao, Categoria.Tipo.SANDUICHE, "Sanduíches")
        elif low == "sopa":
            out["mensagens"] = _tela_categoria(sessao, Categoria.Tipo.SOPA, "Sopas")
        elif low == "bebida":
            out["mensagens"] = _tela_lista_extra(sessao, Categoria.Tipo.BEBIDA, "Bebidas")
        elif low == "sobremesa":
            out["mensagens"] = _tela_lista_extra(sessao, Categoria.Tipo.SOBREMESA, "Sobremesas")
        elif low == "fechar":
            out["mensagens"] = _tela_resumo_carrinho(sessao, perfil)
        elif low == "corrigir":
            out["mensagens"] = _tela_corrigir(sessao, perfil)
        elif low == ID_RECOMECAR:
            lojista = sessao.carrinho_json.get("lojista")
            sessao.carrinho_json = _carrinho_vazio()
            sessao.carrinho_json["canal"] = Pedido.Canal.LOJISTA
            sessao.carrinho_json["lojista"] = lojista
            out["mensagens"] = _com_aviso(["🔄 Pedido reiniciado."],
                                          _tela_menu_lojista(sessao, perfil))
        else:
            out["mensagens"] = [_ERR_LISTA] + _tela_menu_lojista(sessao, perfil)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.LOJISTA_PROTEINA:
        if texto.strip() == ID_MAIS:
            _virar_pagina(sessao, "quentinha")
            out["mensagens"] = _tela_quentinha_proteina(sessao, perfil)
            sessao.save()
            return out
        pid = _resolver(sessao, texto)
        if pid == "voltar":
            out["mensagens"] = _tela_menu_lojista(sessao, perfil)
        elif not pid:
            out["mensagens"] = [_ERR_LISTA] + _tela_quentinha_proteina(sessao, perfil)
        else:
            produto = Produto.objects.filter(id=pid).first()
            if not produto:
                out["mensagens"] = [_ERR_LISTA] + _tela_quentinha_proteina(sessao, perfil)
            else:
                out["mensagens"] = _tela_quentinha_salada(sessao, produto)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.LOJISTA_SALADA:
        salada_id = _resolver(sessao, texto)
        pid = (sessao.carrinho_json.get("quentinha") or {}).get("produto_id")
        produto = Produto.objects.filter(id=pid).first() if pid else None
        salada = Produto.objects.filter(id=salada_id).first() if salada_id else None
        if not produto:
            out["mensagens"] = _tela_quentinha_proteina(sessao, perfil)
        elif not salada:
            out["mensagens"] = [_ERR_LISTA] + _tela_quentinha_salada(sessao, produto)
        else:
            msgs = _add_quentinha(sessao, produto, salada.nome)
            out["mensagens"] = _com_aviso(msgs, _tela_menu_lojista(sessao, perfil))
        sessao.save()
        return out

    if estado == SessaoBot.Estado.SANDUICHE_SALADA:
        escolha = _resolver(sessao, texto)
        pid = (sessao.carrinho_json.get("fixo") or {}).get("produto_id")
        produto = Produto.objects.filter(id=pid).first() if pid else None
        if not produto:
            out["mensagens"] = _tela_menu(sessao, perfil)
        elif escolha not in (SALADA_SIM, SALADA_NAO):
            out["mensagens"] = [_ERR_BOTOES] + _tela_sanduiche_salada(sessao, produto)
        else:
            msgs = _add_sanduiche(sessao, produto, escolha == SALADA_SIM)
            out["mensagens"] = _pos_item_adicionado(sessao, msgs, perfil)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.CEIA:
        from bot import ceia
        out["mensagens"] = ceia.tratar(sessao, texto, out)
        sessao.save()
        return out

    if estado in (SessaoBot.Estado.CEIA_NOME, SessaoBot.Estado.CEIA_ENDERECO):
        # Conversa começada no formato antigo (só nome e endereço): segue no novo.
        out["mensagens"] = _iniciar_ceia(sessao, perfil)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.TIPO_ENTREGA_INICIAL:
        if low == "1" or any(p in low for p in ("entrega", "casa", "delivery", "entregar")):
            sessao.carrinho_json["tipo_entrega"] = "ENTREGA"
            sessao.estado_atual = SessaoBot.Estado.PEDINDO_CEP
            _set_menu(sessao, {})
            out["mensagens"] = [mensagem('PEDIR_CEP', _cliente(sessao), perfil=perfil)]
            sessao.save()
            return out
        elif low == "2" or any(p in low for p in ("retirar", "retirada", "buscar", "pegar", "loja")):
            sessao.carrinho_json["tipo_entrega"] = "RETIRADA"
            # Pulamos o CEP e seguimos para o que a pessoa escolheu no cardápio
            avisos = ["📍 Retirada na loja confirmada!"]
            if not cfg.esta_aberta:
                avisos.append(_aviso_fechado(cfg))
            return _seguir_escolha(telefone, nome, perfil_id, sessao, avisos, perfil, out)
        else:
            # Repete ESTA pergunta. Antes voltava para "cliente ou lojista", e quem
            # respondia "Em casa" era jogado para o começo sem entender por quê.
            out["mensagens"] = [_ERR_LISTA] + _tela_tipo_entrega(sessao, perfil)
            sessao.save()
            return out

    if estado == SessaoBot.Estado.PEDINDO_CEP:
        digitos = _ler_cep(texto)
        if not digitos:
            # "Não sei de cabeça, é no Posto 7": sem CEP o bot não decide, mas alguém
            # da loja decide. O cliente ainda pode digitar o CEP normalmente.
            out["mensagens"] = [botoes(
                mensagem("CEP_INVALIDO", _cliente(sessao), perfil=perfil),
                [{"id": ID_ATENDENTE, "titulo": "💬 Falar com a loja"},
                 {"id": ID_VOLTAR, "titulo": "↩️ Voltar ao menu"}])]
            sessao.save()
            return out
        cep = _normalizar_cep(digitos)
        area = AreaEntrega.por_cep(cep)
        if not area:
            # Recusado, o cliente explicava onde morava ("é aqui no condomínio") e
            # ninguém lia. Agora ele chama alguém da loja, que decide na hora.
            sessao.carrinho_json["cep_recusado"] = cep
            _set_menu(sessao, {})
            out["mensagens"] = [botoes(
                mensagem("FORA_AREA", _cliente(sessao), perfil=perfil),
                [{"id": ID_ATENDENTE, "titulo": "💬 Falar com a loja"},
                 {"id": ID_OUTRO_CEP, "titulo": "🔄 Outro CEP"},
                 {"id": ID_VOLTAR, "titulo": "↩️ Voltar ao menu"}],
            )]
            sessao.save()
            return out
        sessao.carrinho_json["endereco"] = {
            "bairro": area.bairro,
            "area_id": area.id,
            "cep": cep,
            "rua": "",
        }
        # Fora do horário avisamos, mas deixamos continuar (encomenda futura funciona
        # mesmo fechado; o pedido para HOJE fica barrado no menu).
        avisos = ["📍 CEP confirmado!"]
        if not cfg.esta_aberta:
            avisos.append(_aviso_fechado(cfg))
        # Avisos entram no topo da próxima tela: mensagem avulsa custa uma mensagem de serviço.
        return _seguir_escolha(telefone, nome, perfil_id, sessao, avisos, perfil, out)

    if estado == SessaoBot.Estado.MENU_PRINCIPAL:
        encomenda = bool(sessao.carrinho_json.get("encomenda", {}).get("data"))
        loja_fechada = not cfg.esta_aberta
        # Opção 3 (Encomenda): NÃO agenda pelo bot. Avisa que um atendente vai falar
        # com o cliente e encerra a conversa. Se ele mandar outra mensagem, o bot reinicia.
        if cfg.encomenda_comum_oculta and (low == "3" or "encomend" in _normalizar(low)):
            # Botão antigo de "Encomenda outro dia" (ou "3" digitado) com a opção fora
            # do ar: mostra o menu de agora, apontando para a encomenda de Natal.
            nota = ("🎄 Neste fim de ano, as encomendas são pela opção *Natal e Ano Novo*, aqui no menu."
                    if cfg.ceia_aberta else
                    "As encomendas para outro dia voltam a partir de 02/01. 🙂")
            out["mensagens"] = _com_aviso([nota], _tela_menu(sessao, perfil))
            sessao.save()
            return out
        if low == "3":
            aviso = mensagem("ENCOMENDA_CONTATO", _cliente(sessao), perfil=perfil)
            sessao.estado_atual = SessaoBot.Estado.MENU_PRINCIPAL
            sessao.carrinho_json = _carrinho_vazio()
            # Registra e avisa: sem isto o cliente recebia a promessa de contato e
            # nada aparecia no painel nem na caixa de ninguém.
            from pedidos.avisos import avisar_encomenda
            from pedidos.models import Encomenda
            cli = Cliente.objects.filter(telefone=sessao.telefone).first()
            if cli:
                enc = Encomenda.objects.filter(
                    cliente=cli, status=Encomenda.Status.AGUARDANDO
                ).first()
                if not enc:          # não duplica se o cliente tocar duas vezes
                    enc = Encomenda.objects.create(cliente=cli)
                avisar_encomenda(cli, base_url=getattr(settings, "BASE_URL", ""), encomenda=enc)
            out["mensagens"] = [aviso]
            sessao.save()
            return out
        if low == ID_NATAL:
            out["mensagens"] = _iniciar_ceia(sessao, perfil)
            sessao.save()
            return out
        # Pedido para HOJE fica barrado quando a loja está fechada (encomenda passa).
        imediato = low in {"1", "2", "fechar", "finalizar"} or low in MENU_CATEGORIAS
        if imediato and loja_fechada and not encomenda:
            out["mensagens"] = _com_aviso([_aviso_fechado(cfg)], _tela_menu(sessao))
            sessao.save()
            return out
        if imediato and not cep_ok and not encomenda:
            # O cardápio veio antes do CEP. Agora que a pessoa escolheu algo para hoje,
            # pergunta como ela recebe — e volta direto para o que ela escolheu.
            sessao.carrinho_json["_depois_cep"] = low
            out["mensagens"] = _tela_tipo_entrega(sessao, perfil)
            sessao.save()
            return out
        if low in {"fechar", "finalizar"} or texto.strip() == "fechar":
            out["mensagens"] = _tela_resumo_carrinho(sessao, perfil)
        elif low == "1":
            sessao.carrinho_json["montagem"] = {"modo": ItemPedido.Modo.COMPLETA, "acompanhamentos": []}
            out["mensagens"] = _tela_peso(sessao, ItemPedido.Modo.COMPLETA, perfil=perfil)
        elif low == "2":
            out["mensagens"] = _tela_tipo_grande_porcao(sessao, perfil)
        elif low in MENU_CATEGORIAS:
            out["mensagens"] = _tela_categoria(sessao, *MENU_CATEGORIAS[low])
        else:
            out["mensagens"] = _com_aviso([_ERR_LISTA], _tela_menu(sessao))
        sessao.save()
        return out

    if estado == SessaoBot.Estado.ESCOLHENDO_TIPO_GRANDE_PORCAO:
        if low == "1" or low == "proteina" or low == "proteína":
            sessao.carrinho_json["montagem"] = {"modo": ItemPedido.Modo.PROTEINA, "acompanhamentos": []}
            out["mensagens"] = _tela_proteinas(sessao, perfil)
        elif low == "2" or low == "guarnicao" or low == "guarnição" or low == "acompanhamento":
            sessao.carrinho_json["montagem"] = {"modo": ItemPedido.Modo.GUARNICAO, "acompanhamentos": []}
            out["mensagens"] = _tela_guarnicoes(sessao, perfil)
        else:
            out["mensagens"] = [_ERR_LISTA] + _tela_tipo_grande_porcao(sessao, perfil)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.ENCOMENDA_FUTURA:
        data = _parse_data_futura(texto)
        if not data:
            out["mensagens"] = [mensagem("DATA_INVALIDA", _cliente(sessao), perfil=perfil)]
            sessao.save()
            return out
        cjson = sessao.carrinho_json
        cjson["encomenda"] = {"data": data.isoformat()}
        sessao.carrinho_json = cjson
        sessao.estado_atual = SessaoBot.Estado.ENCOMENDA_HORARIO
        msg = f"Ótimo! A encomenda será para o dia {data.strftime('%d/%m/%Y')}.\n\nPara qual horário você deseja? (ex: 12:30)"
        out["mensagens"] = [msg]
        sessao.save()
        return out
        
    if estado == SessaoBot.Estado.ENCOMENDA_HORARIO:
        hora, minuto = _parse_horario(texto)
        if hora is None:
            out["mensagens"] = ["Formato de horário inválido. Digite um horário como 12:30, 15h, ou meio dia."]
            sessao.save()
            return out
        if not (0 <= hora <= 23 and 0 <= minuto <= 59):
            out["mensagens"] = ["Horário inválido. Por favor, digite um horário real (ex: 12:30)."]
            sessao.save()
            return out
        
        hora_str = f"{hora:02d}:{minuto:02d}:00"
        cjson = sessao.carrinho_json
        cjson["encomenda"]["hora"] = hora_str
        sessao.carrinho_json = cjson
        
        data_str = sessao.carrinho_json["encomenda"]["data"]
        from datetime import date
        dt = date.fromisoformat(data_str[:10])
        aviso = mensagem("ENCOMENDA_AGENDADA", _cliente(sessao), perfil=perfil, data=f"{dt.strftime('%d/%m/%Y')} às {hora:02d}:{minuto:02d}")
        out["mensagens"] = [aviso] + _tela_menu(sessao)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.ESCOLHENDO_PESO:
        modo = sessao.carrinho_json["montagem"]["modo"]
        encomenda = bool(sessao.carrinho_json.get("encomenda"))
        tabela = _get_tabela_pesos(modo, encomenda)
        peso = tabela.get(texto.strip())
        if not peso:
            produto = None
            if modo in (ItemPedido.Modo.PROTEINA, ItemPedido.Modo.GUARNICAO):
                pid = sessao.carrinho_json["montagem"].get("produto_id")
                produto = Produto.objects.filter(id=pid).first() if pid else None
            out["mensagens"] = [_ERR_LISTA] + _tela_peso(sessao, modo, produto, perfil=perfil)
        else:
            sessao.carrinho_json["montagem"]["peso_g"] = peso
            if modo == ItemPedido.Modo.COMPLETA:
                out["mensagens"] = _tela_proteinas(sessao, perfil)
            else:
                msgs = _finalizar_grande_porcao(sessao)
                out["mensagens"] = _pos_item_adicionado(sessao, msgs, perfil)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.ESCOLHENDO_ITENS:
        if texto.strip() == ID_MAIS:
            modo = sessao.carrinho_json.get("montagem", {}).get("modo")
            tela = "guarnicoes" if modo == ItemPedido.Modo.GUARNICAO else "proteinas"
            _virar_pagina(sessao, tela)
            out["mensagens"] = (_tela_guarnicoes(sessao, perfil) if tela == "guarnicoes"
                                else _tela_proteinas(sessao, perfil))
            sessao.save()
            return out
        pid = _resolver(sessao, texto)
        if not pid:
            modo = sessao.carrinho_json["montagem"]["modo"]
            if modo == ItemPedido.Modo.GUARNICAO:
                out["mensagens"] = [_ERR_LISTA] + _tela_guarnicoes(sessao, perfil)
            else:
                out["mensagens"] = [_ERR_LISTA] + _tela_proteinas(sessao, perfil)
        else:
            sessao.carrinho_json["montagem"]["produto_id"] = pid
            modo = sessao.carrinho_json["montagem"]["modo"]
            if modo == ItemPedido.Modo.COMPLETA:
                out["mensagens"] = _tela_acompanhamentos(sessao, perfil)
            else:
                out["mensagens"] = _tela_peso(
                    sessao, modo, Produto.objects.get(id=pid), perfil=perfil
                )
        sessao.save()
        return out

    if estado == SessaoBot.Estado.MONTANDO_PRATO:
        if texto.strip() == ID_MAIS:
            m = sessao.carrinho_json.setdefault("montagem", {})
            m["acomp_pagina"] = int(m.get("acomp_pagina") or 0) + 1
            out["mensagens"] = _tela_acompanhamentos(sessao, perfil)
            sessao.save()
            return out
        selecoes_multi = parse_resposta_acompanhamentos(texto)
        if not selecoes_multi and (sessao.carrinho_json.get("_flow") or {}).get("acom_token"):
            # Digitou em vez de usar o formulário: o Flow não abriu ou ela não viu o
            # botão. Reenviar o mesmo Flow a deixou presa (26/10); daqui em diante a
            # montagem segue na lista de toque, que mostra o que já foi escolhido.
            sessao.carrinho_json["_sem_flow"] = True  # vale até o fim do pedido
            sessao.carrinho_json["_flow"].pop("acom_token", None)
        if selecoes_multi:
            out["mensagens"] = _aplicar_acompanhamentos_multi(sessao, selecoes_multi, cfg, perfil)
        elif "," in texto or ";" in texto:
            out["mensagens"] = _adicionar_acompanhamentos(sessao, _parse_selecoes(texto), cfg, perfil)
        else:
            out["mensagens"] = _adicionar_acompanhamentos(sessao, [texto.strip()], cfg, perfil)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.CONFIRMANDO_ITEM:
        if low in _SIM or texto.strip() == "1":
            msgs = _finalizar_completa(sessao)
            out["mensagens"] = _pos_item_adicionado(sessao, msgs, perfil)
        elif low in _CORRIGIR or texto.strip() == "2":
            sessao.carrinho_json["montagem"]["acompanhamentos"] = []
            sessao.carrinho_json["montagem"]["acomp_pagina"] = 0
            out["mensagens"] = _tela_acompanhamentos(sessao, perfil)
        else:
            out["mensagens"] = [_ERR_BOTOES] + _tela_confirmacao(sessao)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.RESUMO_CARRINHO:
        acao = _resolver(sessao, texto) or low
        alvo = texto.strip()
        if alvo in {"pag_cartao", "pag_pix"}:
            sessao.carrinho_json["forma_pagamento"] = (
                Pedido.FormaPagamento.CARTAO if alvo == "pag_cartao"
                else Pedido.FormaPagamento.PIX
            )
            pid, msgs = _iniciar_fechamento(sessao, perfil)
            out["mensagens"], out["checkout_pedido_id"] = msgs, pid
            sessao.save()
            return out
        if acao in {"confirmar", "fechar"} or low in {"confirmar", "fechar", "finalizar", "1"}:
            pid, msgs = _iniciar_fechamento(sessao, perfil)
            out["mensagens"], out["checkout_pedido_id"] = msgs, pid
        elif acao == "corrigir" or low in {"corrigir", "2"}:
            out["mensagens"] = _tela_corrigir(sessao, perfil)
        elif acao == "adicionar" or low == "adicionar":
            out["mensagens"] = _tela_perguntar_adicionar(sessao, perfil)
        else:
            out["mensagens"] = [_ERR_BOTOES] + _tela_resumo_carrinho(sessao, perfil)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.PERGUNTANDO_ADICIONAR:
        acao = _resolver(sessao, texto) or low
        if acao == "bebida" or low == "bebida":
            out["mensagens"] = _tela_lista_extra(sessao, Categoria.Tipo.BEBIDA, "Bebida")
        elif acao == "sobremesa" or low == "sobremesa":
            out["mensagens"] = _tela_lista_extra(sessao, Categoria.Tipo.SOBREMESA, "Sobremesa")
        elif acao == "grande_porcao":
            out["mensagens"] = _tela_tipo_grande_porcao(sessao, perfil)
        elif acao in {"refeicao", "menu"} or low in {"refeicao", "menu"}:
            out["mensagens"] = _tela_menu(sessao, perfil)
        elif acao == "fechar" or low in {"fechar", "voltar", "resumo"}:
            # Antes de cobrar/imprimir, o cliente confere o pedido inteiro.
            out["mensagens"] = _tela_resumo_carrinho(sessao, perfil)
        else:
            out["mensagens"] = [_ERR_LISTA] + _tela_perguntar_adicionar(sessao, perfil)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.OFERTA_BEBIDA:
        if texto.strip() == ID_MAIS:
            tipo = sessao.carrinho_json.get("_extra_tipo", Categoria.Tipo.BEBIDA)
            titulo = "Bebida" if tipo == Categoria.Tipo.BEBIDA else "Sobremesa"
            _virar_pagina(sessao, "extra")
            out["mensagens"] = _tela_lista_extra(sessao, tipo, titulo)
            sessao.save()
            return out
        if low in _PULAR_BEBIDA or texto.strip() in {"pular", "voltar"}:
            out["mensagens"] = _tela_resumo_carrinho(sessao, perfil)
        else:
            pid = _resolver(sessao, texto)
            if pid == "voltar":
                out["mensagens"] = _tela_perguntar_adicionar(sessao, perfil)
            elif not pid:
                tipo = sessao.carrinho_json.get("_extra_tipo", Categoria.Tipo.BEBIDA)
                titulo = "Bebida" if tipo == Categoria.Tipo.BEBIDA else "Sobremesa"
                out["mensagens"] = [_ERR_LISTA] + _tela_lista_extra(sessao, tipo, titulo)
            else:
                produto = Produto.objects.get(id=pid)
                if produto.modo_venda == Produto.ModoVenda.FAIXA:
                    # Bebida/sobremesa vendida por tamanho (ex.: suco 300ml/500ml):
                    # abre a tela de faixas, igual ao caminho de ESCOLHENDO_FIXO.
                    out["mensagens"] = _tela_faixas(sessao, produto)
                else:
                    msgs = _add_unidade(sessao, produto)
                    out["mensagens"] = _pos_item_adicionado(sessao, msgs, perfil)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.PERGUNTANDO_MAIS_ITEM:
        if texto.strip() == "1" or low in _SIM:
            out["mensagens"] = _tela_menu(sessao)
        elif texto.strip() == "2" or low in _NAO:
            out["mensagens"] = _tela_resumo_carrinho(sessao, perfil)
        else:
            out["mensagens"] = [_ERR_BOTOES] + _tela_resumo_carrinho(sessao, perfil)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.ESCOLHENDO_PAGAMENTO:
        alvo = texto.strip()
        if alvo in {"pag_cartao", "pag_pix"} or low in {"cartao", "cartão", "pix"}:
            forma = (Pedido.FormaPagamento.CARTAO
                     if alvo == "pag_cartao" or low in {"cartao", "cartão"}
                     else Pedido.FormaPagamento.PIX)
            sessao.carrinho_json["forma_pagamento"] = forma
            pid, msgs = _iniciar_fechamento(sessao, perfil)
            out["mensagens"], out["checkout_pedido_id"] = msgs, pid
        else:
            out["mensagens"] = [_ERR_BOTOES] + _tela_forma_pagamento(sessao, perfil)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.CORRIGINDO_PEDIDO:
        alvo = texto.strip()
        if alvo.startswith("rm:"):
            itens = sessao.carrinho_json.get("itens") or []
            try:
                idx = int(alvo[3:])
            except ValueError:
                idx = -1
            if 0 <= idx < len(itens):
                removido = itens.pop(idx)
                prod = Produto.objects.filter(id=removido.get("produto_id")).first()
                nome = prod.nome if prod else "Item"
                out["mensagens"] = [T(f"🗑️ {nome} saiu do pedido.")] + _tela_corrigir(sessao, perfil)
            else:
                out["mensagens"] = [_ERR_LISTA] + _tela_corrigir(sessao, perfil)
        elif alvo == "adicionar":
            out["mensagens"] = _tela_perguntar_adicionar(sessao, perfil)
        elif alvo == "voltar_resumo":
            out["mensagens"] = _tela_resumo_carrinho(sessao, perfil)
        else:
            out["mensagens"] = [_ERR_LISTA] + _tela_corrigir(sessao, perfil)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.PEDINDO_ENDERECO_COMPLETO:
        sessao.carrinho_json.setdefault("endereco", {})["rua"] = texto
        # Via _iniciar_fechamento, não _checkout direto: falta perguntar a forma de
        # pagamento, e chamar o checkout aqui pulava essa etapa.
        pid, msgs = _iniciar_fechamento(sessao, perfil)
        out["mensagens"], out["checkout_pedido_id"] = msgs, pid
        sessao.save()
        return out

    if estado == SessaoBot.Estado.ESCOLHENDO_FIXO:
        if texto.strip() == ID_MAIS:
            info = sessao.carrinho_json.get("_ultimo_tipo_fixo") or {}
            _virar_pagina(sessao, "categoria")
            out["mensagens"] = _tela_categoria(sessao, info.get("tipo"), info.get("titulo", "itens"))
            sessao.save()
            return out
        pid = _resolver(sessao, texto)
        if not pid:
            info = sessao.carrinho_json.get("_ultimo_tipo_fixo") or {}
            titulo = info.get("titulo", "itens")
            out["mensagens"] = [_ERR_LISTA] + _tela_categoria(sessao, info.get("tipo"), titulo)
        else:
            produto = Produto.objects.get(id=pid)
            if produto.modo_venda == Produto.ModoVenda.FAIXA:
                out["mensagens"] = _tela_faixas(sessao, produto)
            elif produto.categoria.tipo == Categoria.Tipo.SANDUICHE:
                # A arte anuncia "salada opcional": perguntar evita sanduíche
                # chegando com salada para quem não queria, e vice-versa.
                out["mensagens"] = _tela_sanduiche_salada(sessao, produto)
            else:
                msgs = _add_unidade(sessao, produto)
                out["mensagens"] = _pos_item_adicionado(sessao, msgs, perfil)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.ESCOLHENDO_FAIXA:
        fid = _resolver(sessao, texto)
        if not fid:
            fixo = sessao.carrinho_json.get("fixo") or {}
            produto = Produto.objects.filter(id=fixo.get("produto_id")).first()
            if produto:
                out["mensagens"] = [_ERR_LISTA] + _tela_faixas(sessao, produto)
            else:
                out["mensagens"] = [_ERR_LISTA] + _tela_menu(sessao)
        else:
            from cardapio.models import FaixaPreco
            msgs = _add_faixa(sessao, FaixaPreco.objects.select_related("produto").get(id=fid))
            out["mensagens"] = _pos_item_adicionado(sessao, msgs, perfil)
        sessao.save()
        return out

    if estado == SessaoBot.Estado.AGUARDANDO_PAGAMENTO:
        # Único estado onde o cliente ficava sem botão: a saída era digitar "cancelar".
        out["mensagens"] = [
            botoes(
                mensagem("AGUARDANDO_PAGAMENTO", _cliente(sessao), perfil=perfil),
                [{"id": ID_RECOMECAR, "titulo": "🔄 Fazer novo pedido"}],
            )
        ]
        sessao.save()
        return out

    out["mensagens"] = _saudacao(sessao, perfil)
    sessao.save()
    return out


# Id de botão/lista tocado ("pt:2", "pedir_atendente", "7") não é nome nem endereço.
import re as _re
_E_TOQUE_ID = _re.compile(r"^(\d{1,2}|[a-z_]+(:[\w,]+)?|multi:[\d,]+)$")


def _seguir_escolha(telefone, nome, perfil_id, sessao, avisos, perfil, out) -> dict:
    """Depois de entrega/retirada e CEP, volta para o que a pessoa tocou no cardápio.

    Reaproveita o próprio fluxo (como se ela tivesse tocado de novo na opção), para
    não existir um segundo caminho de "montar refeição" que poderia divergir.
    """
    pendente = sessao.carrinho_json.pop("_depois_cep", None)
    if not pendente:
        out["mensagens"] = _com_aviso(avisos, _entrar_menu(sessao, perfil))
        sessao.save()
        return out
    sessao.estado_atual = SessaoBot.Estado.MENU_PRINCIPAL
    sessao.save()
    seguinte = _core_fluxo(telefone, pendente, nome, perfil_id)
    seguinte["mensagens"] = _com_aviso(avisos, seguinte["mensagens"])
    return seguinte


def _iniciar_ceia(sessao, perfil=None) -> list:
    """Natal e Ano Novo: manda o cardápio da Ceia e abre a encomenda (bot/ceia.py)."""
    from bot import ceia
    from cardapio.models import FotoCardapio

    cfg = ConfiguracaoLoja.get()
    if not cfg.ceia_aberta:
        return _com_aviso(["🎄 As encomendas de Natal e Ano Novo já foram encerradas."],
                          _tela_menu(sessao, perfil))
    foto = (FotoCardapio.objects.filter(id=cfg.foto_ceia_id).only("id", "titulo", "legenda").first()
            if cfg.foto_ceia_id else None)
    return ceia.iniciar(sessao, foto)



def _saudacao(sessao, perfil=None) -> list[str]:
    """Primeira tela: cliente ou lojista.

    Vem antes do CEP porque o lojista não tem CEP a informar — o destino dele é uma
    loja de shopping, com taxa própria e um cardápio curto.
    """
    from pedidos.models import PontoLojista

    cliente = _cliente(sessao)
    texto_boas_vindas = mensagem("BOAS_VINDAS", cliente, perfil=perfil)

    # Sem ponto cadastrado não há caminho de lojista a oferecer: abre direto no
    # fluxo do cliente, como era antes.
    if not PontoLojista.objects.filter(ativo=True).exists():
        sessao.carrinho_json["canal"] = Pedido.Canal.CLIENTE
        return _com_aviso([texto_boas_vindas], _entrar_menu(sessao, perfil))

    sessao.estado_atual = SessaoBot.Estado.ESCOLHENDO_PUBLICO
    _set_menu(sessao, {"cliente": "cliente", "lojista": "lojista"})
    linhas = [
        {"id": "cliente", "titulo": "🏠 Sou cliente", "descricao": "Entrega em casa ou retirada na loja"},
        {"id": "lojista", "titulo": "🏬 Sou lojista", "descricao": "Entrega na sua loja do shopping"},
    ]
    corpo = f"{texto_boas_vindas}\n\nO pedido é para você ou para a sua loja?"
    return [lista(corpo, "Ver opções", linhas)]


def _tela_tipo_entrega(sessao, perfil=None, cabecalho="") -> list[str]:
    """Entrega ou retirada — o caminho do cliente comum."""
    sessao.estado_atual = SessaoBot.Estado.TIPO_ENTREGA_INICIAL
    _set_menu(sessao, {"1": "entrega", "2": "retirada"})
    linhas = [
        {"id": "1", "titulo": "🛵 Entrega em domicílio", "descricao": "Calcularemos a taxa pelo CEP"},
        {"id": "2", "titulo": "🏬 Vou retirar na loja", "descricao": "Sem taxa de frete"},
        dict(LINHA_VOLTAR),
    ]
    corpo = "Como você deseja receber o seu pedido?"
    if cabecalho:
        corpo = f"{cabecalho}\n\n{corpo}"
    return [lista(corpo, "Opções de Entrega", linhas)]



# ===================== Caminho do lojista =====================
def _e_lojista(sessao) -> bool:
    return (sessao.carrinho_json.get("canal") or "") == Pedido.Canal.LOJISTA


def _e_cliente(sessao) -> bool:
    """Já disse "Sou cliente": o menu dele existe mesmo antes do CEP."""
    return (sessao.carrinho_json.get("canal") or "") == Pedido.Canal.CLIENTE


def _aviso_pausa(cfg) -> dict:
    """Aviso de delivery fechado. Com a Ceia no ar, vem com o botão da encomenda,
    que não depende do delivery (é retirada na loja em outro dia)."""
    if not cfg.ceia_aberta:
        return T(cfg.texto_pausa())
    return botoes(cfg.texto_pausa().rstrip() + "\n\n🎄 As encomendas de *Natal e Ano Novo* "
                  "continuam abertas:", [{"id": ID_NATAL, "titulo": "🎄 Natal e Ano Novo"}])


def _aviso_fechado(cfg) -> str:
    """A frase de loja fechada, igual em todo lugar.

    Estava escrita em quatro pontos com redações diferentes. Curta de propósito: a
    opção de encomenda já aparece tocável no menu, então explicá-la aqui só repete.
    """
    return (f"ℹ️ Estamos fechados no momento, horário de funcionamento das "
            f"{cfg.hora_abertura:%H:%M} às {cfg.hora_fechamento:%H:%M}.")


def _ler_cep(texto: str) -> str:
    """Os 8 digitos do CEP, aceitando como as pessoas escrevem de verdade.

    O padrao antigo so aceitava 22793-060 ou 22793060. "22793 060", "22793.060" e
    "22.793-060" caiam como CEP invalido -- e o aviso dizia que o endereco estava
    fora da area, quando o bot nem tinha conseguido ler o numero.
    """
    import re
    m = re.search(r"(?<!\d)(\d{2})\.?(\d{3})[\s.\-]?(\d{3})(?!\d)", texto or "")
    return "".join(m.groups()) if m else ""


def _menu_do_canal(sessao, perfil=None) -> list:
    """Menu inicial do canal em que a pessoa está — cliente ou lojista."""
    return _tela_menu_lojista(sessao, perfil) if _e_lojista(sessao) else _tela_menu(sessao, perfil)


def _taxa_entrega(sessao, cfg) -> Decimal:
    """A taxa do pedido, num lugar só.

    Estava repetida em quatro pontos do fluxo (resumo, checkout, total e conferência).
    Com o lojista virando uma terceira regra, esquecer uma cópia significaria cobrar
    frete errado — de quem retira ou de quem é lojista.
    """
    from pedidos.models import PontoLojista

    if sessao.carrinho_json.get("tipo_entrega") == Pedido.TipoEntrega.RETIRADA:
        return Decimal("0.00")
    if _e_lojista(sessao):
        pid = (sessao.carrinho_json.get("lojista") or {}).get("ponto_id")
        ponto = PontoLojista.objects.filter(id=pid).first() if pid else None
        if ponto:
            return ponto.taxa_entrega
    return cfg.taxa_entrega


def _aviso_retirada_lojista(cfg) -> str:
    return (f"🕔 A entrega nos shoppings vai até as *{cfg.lojista_entrega_ate:%H:%M}*. "
            "A partir de agora o pedido fica para *retirar aqui no restaurante* "
            "(sem taxa de entrega).").replace(":00*", "h*")


def _ajustar_entrega_lojista(sessao, cfg) -> str:
    """Entrega ou retirada do lojista conforme o relógio. Devolve o aviso se mudou.

    Depois do horário (17h) não há entregador para os shoppings: o pedido passa a
    retirada, sem taxa. No dia seguinte, quem tinha virado retirada por causa do
    horário volta a receber na loja dele sem precisar escolher o shopping de novo.
    """
    if not _e_lojista(sessao):
        return ""
    dados = sessao.carrinho_json.get("lojista") or {}
    tipo = sessao.carrinho_json.get("tipo_entrega")
    if cfg.entrega_lojista_encerrada:
        if tipo == Pedido.TipoEntrega.RETIRADA:
            return ""
        sessao.carrinho_json["tipo_entrega"] = Pedido.TipoEntrega.RETIRADA
        dados["retirada_pelo_horario"] = True
        sessao.carrinho_json["lojista"] = dados
        return _aviso_retirada_lojista(cfg)
    if dados.pop("retirada_pelo_horario", None):
        sessao.carrinho_json["lojista"] = dados
        sessao.carrinho_json["tipo_entrega"] = Pedido.TipoEntrega.ENTREGA
        if dados.get("loja"):
            return f"🛵 Entrega nos shoppings funcionando! Levamos em {dados.get('ponto_nome', '')} · {dados['loja']}."
    return ""


def _tela_pontos_lojista(sessao, perfil=None) -> list:
    """Os shoppings atendidos, para tocar — nada de digitar endereço."""
    from pedidos.models import PontoLojista

    pontos = list(PontoLojista.objects.filter(ativo=True))
    if not pontos:
        return _tela_tipo_entrega(sessao, perfil)
    aviso = _ajustar_entrega_lojista(sessao, ConfiguracaoLoja.get())
    sessao.estado_atual = SessaoBot.Estado.ESCOLHENDO_PONTO
    _set_menu(sessao, {f"pt:{p.id}": p.id for p in pontos})
    linhas = [{"id": f"pt:{p.id}", "titulo": p.nome, "descricao": p.endereco} for p in pontos[:10]]
    corpo = "Em qual shopping fica a sua loja?"
    if aviso:
        corpo = f"{aviso}\n\n{corpo}"
    return [lista(corpo, "Ver shoppings", linhas[:9] + [dict(LINHA_VOLTAR)])]


def _tela_pedir_loja(sessao, ponto) -> list:
    """Único ponto digitado do fluxo: sem o nome da loja o entregador não acha o destino."""
    sessao.estado_atual = SessaoBot.Estado.PEDINDO_LOJA
    _set_menu(sessao, {})
    retirada = sessao.carrinho_json.get("tipo_entrega") == Pedido.TipoEntrega.RETIRADA
    para_que = "para identificarmos o seu pedido" if retirada else "para o entregador levar certinho"
    # Botão de saída junto do pedido de texto: a pessoa digita a loja ou, se escolheu o
    # shopping errado, toca e volta — sem precisar descobrir que "voltar" é uma palavra.
    return [botoes(
        f"📍 {ponto.nome} confirmado!\n\n"
        f"Agora me diga o *nome ou número da sua loja*, {para_que}.\n"
        "_Ex.: Loja 105 — Chilli Beans_",
        [{"id": ID_VOLTAR, "titulo": "↩️ Trocar shopping"}],
    )]


def _tela_menu_lojista(sessao, perfil=None) -> list:
    """Menu curto: quem pede no meio do expediente não quer navegar cardápio."""
    sessao.estado_atual = SessaoBot.Estado.LOJISTA_MENU
    cfg = ConfiguracaoLoja.get()
    # Fechado não há o que pedir, e o lojista não tem encomenda como saída: mostrar
    # o cardápio seria oferecer o que não dá para entregar.
    if not cfg.esta_aberta:
        _set_menu(sessao, {})
        return [T(_aviso_fechado(cfg))]
    aviso_horario = _ajustar_entrega_lojista(sessao, cfg)
    itens = sessao.carrinho_json.get("itens") or []
    _set_menu(sessao, {"quentinha": "quentinha", "sanduiche": "sanduiche", "sopa": "sopa",
                       "bebida": "bebida", "sobremesa": "sobremesa", "fechar": "fechar",
                       "corrigir": "corrigir"})
    linhas = [
        {"id": "quentinha", "titulo": "🍱 Quentinha Padrão",
         "descricao": "Proteína + arroz, feijão, farofa e salada"},
        {"id": "sanduiche", "titulo": "🥪 Sanduíches", "descricao": "No pão francês ou brioche"},
        {"id": "sopa", "titulo": "🍲 Sopas", "descricao": "Caldo do dia"},
        {"id": "bebida", "titulo": "🥤 Bebidas", "descricao": "Refrigerante, suco, mate"},
        {"id": "sobremesa", "titulo": "🍮 Sobremesa", "descricao": "Para adoçar o dia"},
    ]
    cab = ""
    if itens:
        total = sum(Decimal(str(i["subtotal"])) for i in itens)
        cab = f"🛒 Carrinho: {len(itens)} item(ns) — {_moeda(total)}\n\n"
        linhas.append({"id": "fechar", "titulo": "✅ Fechar pedido",
                       "descricao": "Conferir e pagar"})
        linhas.append({"id": "corrigir", "titulo": "✏️ Corrigir pedido",
                       "descricao": "Tirar um item do carrinho"})
        linhas.append({"id": ID_RECOMECAR, "titulo": "🔄 Recomeçar pedido",
                       "descricao": "Esvazia o carrinho"})
    if aviso_horario:
        cab = f"{aviso_horario}\n\n{cab}"
    elif sessao.carrinho_json.get("tipo_entrega") == Pedido.TipoEntrega.RETIRADA:
        cab = f"🏬 Pedido para *retirar no restaurante*.\n\n{cab}"
    return [lista(cab + "O que você deseja?", "Ver opções", linhas)]


def _tela_quentinha_proteina(sessao, perfil=None) -> list:
    """As proteínas da quentinha, cada uma com seu preço e sua janela de horário."""
    produtos = _disponiveis(Categoria.Tipo.QUENTINHA)
    if not produtos:
        quando = _horario_disponibilidade(Categoria.Tipo.QUENTINHA)
        aviso = "No momento não há quentinha disponível."
        if quando:
            aviso += f"\n🕒 Servimos {quando}."
        return _com_aviso([aviso], _tela_menu_lojista(sessao, perfil))
    sessao.estado_atual = SessaoBot.Estado.LOJISTA_PROTEINA
    rows, mapa = _rows_produtos(produtos, com_preco=True, cliente=_cliente(sessao),
                                max_rows=MAX_ACOMP_LISTADOS)
    mapa["voltar"] = "voltar"
    _set_menu(sessao, mapa)
    _marcar_tela(sessao, "quentinha")
    voltar = [{"id": "voltar", "titulo": "↩️ Voltar", "descricao": "Sem escolher"}]
    corpo = (f"🍱 *Quentinha Padrão*\nVem com {ConfiguracaoLoja.get().quentinha_inclui}.\n\n"
             "Escolha a proteína:")
    return [lista_paginada(corpo, "Ver proteínas", rows,
                           _pagina(sessao, "quentinha"), fixas=voltar)]


# A salada vai no campo `variacao` do item, que já é impresso na comanda — assim a
# cozinha vê a escolha sem precisar de campo novo.
def _saladas_quentinha():
    """As saladas cadastradas que estão no ar agora.

    São produtos do cardápio, então salada marcada como esgotada no Modo Cozinha
    some daqui sozinha — sem lista paralela para alguém esquecer de atualizar.
    """
    cfg = ConfiguracaoLoja.get()
    return [p for p in cfg.quentinha_saladas.filter(ativo=True) if p.disponivel_agora]


def _tela_quentinha_salada(sessao, produto) -> list:
    saladas = _saladas_quentinha()
    if not saladas:
        # Sem salada cadastrada (ou todas acabaram) a quentinha vai sem, em vez de
        # prender o lojista numa tela de escolha vazia.
        msgs = _add_quentinha(sessao, produto, "sem salada")
        return _com_aviso(msgs, _tela_menu_lojista(sessao))
    sessao.carrinho_json["quentinha"] = {"produto_id": produto.id}
    sessao.estado_atual = SessaoBot.Estado.LOJISTA_SALADA
    _set_menu(sessao, {f"sal:{p.id}": p.id for p in saladas})
    linhas = [{"id": f"sal:{p.id}", "titulo": p.nome, "descricao": p.descricao or ""}
              for p in saladas[:9]] + [dict(LINHA_VOLTAR)]
    return [lista(f"*{produto.nome}* escolhida!\n\nQual salada vai junto?", "Ver saladas", linhas)]


def _add_quentinha(sessao, produto, salada_nome: str) -> list[str]:
    preco = preco_para(produto, _cliente(sessao))
    sessao.carrinho_json["itens"].append({
        "modo": ItemPedido.Modo.FIXO, "produto_id": produto.id, "peso_g": None,
        "variacao": salada_nome, "acompanhamentos": [],
        "preco_unitario": str(preco), "quantidade": 1, "subtotal": str(preco),
    })
    sessao.carrinho_json["quentinha"] = {}
    return [f"✅ Adicionado: {produto.nome} com {salada_nome} — {_moeda(preco)}"]


# ===================== Sanduíche: com ou sem salada =====================
SALADA_SIM, SALADA_NAO = "sand:sim", "sand:nao"


NOME_SALADA_SANDUICHE = "Alface e Tomate"


def _salada_sanduiche_disponivel() -> bool:
    """A salada é um produto de verdade, então a cozinha pode marcá-la como esgotada.

    Sem esta checagem o bot seguiria oferecendo "com salada" depois de o alface
    acabar, e a comanda pediria o que não existe.
    """
    p = Produto.objects.filter(
        nome__iexact=NOME_SALADA_SANDUICHE, categoria__tipo=Categoria.Tipo.ADICIONAL
    ).first()
    return bool(p and p.disponivel_agora)


def _tela_sanduiche_salada(sessao, produto) -> list:
    """A arte diz "salada opcional", então o bot pergunta em vez de supor."""
    preco = preco_para(produto, _cliente(sessao))
    if not _salada_sanduiche_disponivel():
        msgs = _add_sanduiche(sessao, produto, com_salada=False)
        return _com_aviso(["ℹ️ A salada acabou hoje — o sanduíche vai sem."] + msgs,
                          _tela_perguntar_adicionar(sessao))
    sessao.carrinho_json["fixo"] = {"produto_id": produto.id}
    sessao.estado_atual = SessaoBot.Estado.SANDUICHE_SALADA
    _set_menu(sessao, {SALADA_SIM: SALADA_SIM, SALADA_NAO: SALADA_NAO})
    return [botoes(
        f"*{produto.nome}* — {_moeda(preco)}\n\nQuer com salada? (alface e tomate, sem custo)",
        [{"id": SALADA_SIM, "titulo": "Com salada"},
         {"id": SALADA_NAO, "titulo": "Sem salada"},
         {"id": ID_VOLTAR, "titulo": "↩️ Voltar"}],
    )]


def _add_sanduiche(sessao, produto, com_salada: bool) -> list[str]:
    preco = preco_para(produto, _cliente(sessao))
    rotulo = "com salada" if com_salada else "sem salada"
    sessao.carrinho_json["itens"].append({
        "modo": ItemPedido.Modo.FIXO, "produto_id": produto.id, "peso_g": None,
        "variacao": rotulo, "acompanhamentos": [],
        "preco_unitario": str(preco), "quantidade": 1, "subtotal": str(preco),
    })
    sessao.carrinho_json["fixo"] = {}
    return [f"✅ Adicionado: {produto.nome} ({rotulo}) — {_moeda(preco)}"]


def _registrar_conversa(telefone: str, texto_in: str, mensagens_out: list):
    """Grava o bate-papo (entrada do cliente + respostas do bot) para o monitor."""
    from pedidos.models import LogMensagem
    if texto_in:
        LogMensagem.objects.create(telefone=telefone, direcao=LogMensagem.Direcao.ENTRADA, texto=texto_in)
    for m in mensagens_out:
        LogMensagem.objects.create(
            telefone=telefone, direcao=LogMensagem.Direcao.SAIDA, texto=texto_plano(m)
        )



async def processar_mensagem(telefone: str, texto: str, nome: str = "", perfil_id=None, registrar: bool = True) -> list[str]:
    resultado = await sync_to_async(_core)(telefone, texto, nome, perfil_id)
    mensagens = resultado["mensagens"]
    pedido_id = resultado.get("checkout_pedido_id")
    if pedido_id:
        from pagamentos.asaas import AsaasError, criar_cobranca_pix
        pedido = await sync_to_async(
            lambda: Pedido.objects.select_related("cliente").get(pk=pedido_id)
        )()
        try:
            dados = await criar_cobranca_pix(pedido)
            from pagamentos.pix_whatsapp import montar_mensagens_pix
            # montar_mensagens_pix consulta o banco (ConfiguracaoLoja, itens do pedido).
            # Sob ASGI isso precisa sair do loop, senão o Django levanta
            # SynchronousOnlyOperation e o cliente nao recebe mensagem nenhuma.
            mensagens.extend(await sync_to_async(montar_mensagens_pix)(pedido, dados))
        except Exception as exc:
            # Qualquer falha aqui (Asaas, rede, ORM) nao pode engolir a confirmacao do
            # pedido: o cliente precisa ao menos saber que o pedido entrou.
            nivel = "Asaas falhou" if isinstance(exc, AsaasError) else "Falha ao montar o Pix"
            # A mensagem prometia um atendente que nunca era chamado. Agora o cliente
            # recebe o link do atendimento, já dizendo qual pedido ficou sem Pix.
            link = await sync_to_async(link_falar_com_loja)(
                f"Oi! Fiz o pedido #{pedido_id} pelo WhatsApp e o Pix não foi gerado. "
                "Como faço para pagar?")
            mensagens.append(
                f"Seu pedido #{pedido_id} está guardado, mas não consegui gerar o Pix agora. 😕\n\n"
                f"Toque no link para nossa equipe te mandar o Pix:\n{link}")
            import logging
            logging.getLogger(__name__).exception("%s no pedido #%s: %s", nivel, pedido_id, exc)
    sinal_id = resultado.get("ceia_sinal_id")
    if sinal_id:
        mensagens.extend(await _mensagens_pix_sinal(sinal_id))
    if registrar:
        await sync_to_async(_registrar_conversa)(telefone, texto, mensagens)
    return normalizar_mensagens(mensagens)


async def _mensagens_pix_sinal(encomenda_id: int) -> list:
    """Pix do sinal da encomenda de Natal. Se falhar, a encomenda já está gravada:
    o cliente recebe o link do atendimento para pagar de outro jeito."""
    from bot.ceia import botoes_trocar_sinal
    from pagamentos.asaas import criar_cobranca_sinal
    from pedidos.models import EncomendaNatal

    enc = await sync_to_async(EncomendaNatal.objects.get)(pk=encomenda_id)
    try:
        if enc.sinal_pix and enc.sinal_cobranca_id:
            # Voltou da loja para o Pix: a cobrança de antes continua valendo.
            # Gerar outra deixaria duas cobranças abertas para o mesmo sinal.
            copia_cola = enc.sinal_pix
        else:
            copia_cola = (await criar_cobranca_sinal(enc))["pix_copia_cola"]
        return [T("💠 *Pix do sinal* — copie o código da próxima mensagem e cole no app do seu "
                  "banco, em *Pix Copia e Cola*:"),
                T(copia_cola),
                botoes("Prefere pagar o sinal direto na loja? É só tocar abaixo.",
                       botoes_trocar_sinal(enc))]
    except Exception as exc:
        import logging
        logging.getLogger(__name__).exception("Pix do sinal da encomenda #%s: %s", encomenda_id, exc)
        link = await sync_to_async(link_falar_com_loja)(
            f"Oi! Fiz a encomenda de Natal nº {encomenda_id} pelo WhatsApp e o Pix do sinal "
            "não foi gerado. Como faço para pagar?")
        return [T("Não consegui gerar o Pix do sinal agora. 😕 Sua encomenda está guardada.\n\n"
                  f"Toque no link para nossa equipe te ajudar com o pagamento:\n{link}"),
                botoes("Ou, se preferir, pague o sinal direto na loja:", botoes_trocar_sinal(enc))]