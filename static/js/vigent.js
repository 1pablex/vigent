// Comportamentos das telas, ligados por atributos data- no HTML.
// Nenhum template tem script inline nem atributo on...=: a Content-Security-Policy
// (script-src 'self') só permite scripts servidos pelo próprio Vigent.
//
//   data-envio-automatico   <select> que envia o formulário ao trocar a opção (filtros)
//   data-confirmar="texto"  <form> ou botão que pede confirmação antes de enviar
//   data-imprimir           botão que abre a impressão da página (certificado)
//   data-revelar            <form> do "Ver completo" (auditoria e colaboradores): busca o registro inteiro
//                           (POST com CSRF) e troca o texto mascarado da linha pelo completo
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
    formulario.addEventListener("submit", function (evento) {
      evento.preventDefault();
      const botao = formulario.querySelector("button");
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
          const linha = formulario.closest("tr");
          Object.keys(dados.campos).forEach(function (campo) {
            const celula = linha.querySelector('[data-campo="' + campo + '"]');
            if (celula) {
              celula.textContent = dados.campos[campo];
            }
          });
          botao.textContent = "Revelado";
        })
        .catch(function () {
          botao.disabled = false;
          botao.textContent = "Tente de novo";
        });
    });
  });
})();
