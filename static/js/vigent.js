// Comportamentos das telas, ligados por atributos data- no HTML.
// Nenhum template tem script inline nem atributo on...=: a Content-Security-Policy
// (script-src 'self') só permite scripts servidos pelo próprio Vigent.
//
//   data-envio-automatico   <select> que envia o formulário ao trocar a opção (filtros)
//   data-confirmar="texto"  <form> ou botão que pede confirmação antes de enviar
//   data-imprimir           botão que abre a impressão da página (certificado)
//   data-revelar            <form> do olho "Ver completo" (auditoria e colaboradores): o 1º clique
//                           busca o registro inteiro (POST com CSRF, fica na auditoria) e troca o
//                           texto mascarado da linha pelo completo; os seguintes alternam entre
//                           mascarado e completo sem nova requisição
(function () {
  "use strict";

  document.querySelectorAll("[data-envio-automatico]").forEach(function (campo) {
    campo.addEventListener("change", function () {
      campo.form.submit();
    });
  });

  // A confirmação pode estar no <form> (vale para qualquer envio) ou num botão (vale só
  // quando aquele botão envia: "Publicar" confirma, "Voltar e editar" não).
  document.querySelectorAll("form").forEach(function (formulario) {
    if (!formulario.matches("[data-confirmar]") && !formulario.querySelector("[data-confirmar]")) {
      return;
    }
    formulario.addEventListener("submit", function (evento) {
      const botao = evento.submitter;
      const mensagem = (botao && botao.dataset.confirmar) || formulario.dataset.confirmar;
      if (mensagem && !window.confirm(mensagem)) {
        evento.preventDefault();
      }
    });
  });

  document.querySelectorAll("[data-imprimir]").forEach(function (botao) {
    botao.addEventListener("click", function () {
      window.print();
    });
  });

  // textContent (nunca innerHTML): o valor revelado é exibido como texto, sem virar HTML.
  document.querySelectorAll("form[data-revelar]").forEach(function (formulario) {
    const botao = formulario.querySelector("button");
    const linha = formulario.closest("tr");
    let textos = null;   // por campo: {mascarado, completo}; preenchido no 1º clique
    let revelado = false;

    function mostrar(completo) {
      Object.keys(textos).forEach(function (campo) {
        const celula = linha.querySelector('[data-campo="' + campo + '"]');
        if (celula) {
          celula.textContent = completo ? textos[campo].completo : textos[campo].mascarado;
        }
      });
      revelado = completo;
      const rotulo = completo ? "Ocultar" : "Ver completo";
      botao.setAttribute("aria-label", rotulo);
      botao.title = rotulo;
      botao.setAttribute("aria-pressed", completo ? "true" : "false");
      botao.querySelectorAll("[data-olho]").forEach(function (icone) {
        icone.toggleAttribute("hidden", (icone.dataset.olho === "fechado") !== completo);
      });
    }

    formulario.addEventListener("submit", function (evento) {
      evento.preventDefault();
      if (textos) {   // já buscado: só alterna, sem nova requisição nem novo log
        mostrar(!revelado);
        return;
      }
      botao.disabled = true;
      fetch(formulario.action, {
        method: "POST",
        body: new FormData(formulario),
        credentials: "same-origin",
        headers: {"Accept": "application/json"}
      })
        .then(function (resposta) {
          if (!resposta.ok) {
            throw new Error(String(resposta.status));
          }
          return resposta.json();
        })
        .then(function (dados) {
          textos = {};
          Object.keys(dados.campos).forEach(function (campo) {
            const celula = linha.querySelector('[data-campo="' + campo + '"]');
            textos[campo] = {
              mascarado: celula ? celula.textContent : "",
              completo: dados.campos[campo]
            };
          });
          botao.disabled = false;
          mostrar(true);
        })
        .catch(function () {
          botao.disabled = false;
          botao.setAttribute("aria-label", "Tente de novo");
          botao.title = "Tente de novo";
        });
    });
  });
})();
